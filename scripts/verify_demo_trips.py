"""Verify one demo trip through the real passenger search and booking API."""

from __future__ import annotations

import asyncio
from datetime import date
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from uuid import uuid4

from httpx2 import AsyncClient

from backend.app.database import load_environment, mongo_client, required_setting, sqlserver_connection
from scripts.initialize_schema import application_database
from scripts.seed_demo_trips import EVIDENCE as SEED_EVIDENCE, database_counts

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "phase11" / "demo_booking_verification.json"


def seeded_trips() -> list[dict]:
    result = json.loads(SEED_EVIDENCE.read_text())
    return result["trips"]


def cleanup_booking(booking_id: int | None) -> None:
    if booking_id is None:
        return
    from bson import json_util

    related_events = []
    with sqlserver_connection(database=application_database(), timeout=120) as conn:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT event_id,collection_name,payload FROM dbo.ApiEventOutbox")
            for row in cur.fetchall():
                try:
                    document = json_util.loads(row["payload"])
                    if int(document.get("booking_id", -1)) == booking_id:
                        related_events.append((row["event_id"], row["collection_name"]))
                except (ValueError, TypeError):
                    continue
            cur.execute("""UPDATE dbo.Booking SET booking_status='CANCELLED',
                    cancelled_at=COALESCE(cancelled_at,SYSUTCDATETIME()),
                    released_at=COALESCE(released_at,SYSUTCDATETIME())
                WHERE booking_id=%s AND booking_status IN ('HELD','CONFIRMED')""", (booking_id,))
            cur.execute("DELETE dbo.Payment WHERE booking_id=%s", (booking_id,))
            cur.execute("DELETE dbo.Booking WHERE booking_id=%s", (booking_id,))
            for event_id, _ in related_events:
                cur.execute("DELETE dbo.ApiEventOutbox WHERE event_id=%s", (event_id,))
        conn.commit()
    if related_events:
        with mongo_client() as client:
            db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
            for event_id, collection in related_events:
                db[collection].delete_one({"_id": event_id})


async def run_flow(trips: list[dict], base_url: str, remember_booking) -> dict:
    headers = {"Authorization": f"Bearer {required_setting('PASSENGER_API_TOKEN')}"}
    trip = trips[0]
    async with AsyncClient(base_url=base_url, timeout=20) as client:
        search_checks = []
        for candidate in trips:
            response = await client.get("/api/passenger/trips/search", params={
                "origin": candidate["origin"], "destination": candidate["destination"],
                "departure_date": date.fromisoformat(candidate["departure_date"]).isoformat(),
            }, headers=headers)
            assert response.status_code == 200, f"search returned {response.status_code}"
            matches = response.json()["items"]
            assert any(row["trip_id"] == candidate["trip_id"] for row in matches), \
                f"seeded trip {candidate['trip_id']} was not returned by passenger search"
            search_checks.append({"trip_id": candidate["trip_id"], "origin": candidate["origin"],
                                  "destination": candidate["destination"],
                                  "departure_date": candidate["departure_date"],
                                  "search_status": response.status_code, "trip_found": True})

        seats_response = await client.get(
            f"/api/passenger/trips/{trip['trip_id']}/seats", headers=headers
        )
        assert seats_response.status_code == 200
        seats = seats_response.json()["items"]
        seat = next((row for row in seats if row["seat_status"] == "AVAILABLE"), None)
        assert seat, "seeded trip has no available seat"

        held = await client.post("/api/passenger/bookings/hold", headers=headers,
                                 json={"trip_id": trip["trip_id"], "seat_no": seat["seat_no"]})
        assert held.status_code == 201, f"seat hold returned {held.status_code}"
        booking_id = int(held.json()["booking"]["booking_id"])
        remember_booking(booking_id)
        gateway_id = f"demo-trip-verify-{uuid4().hex}"
        confirmed = await client.post("/api/passenger/bookings/confirm", headers=headers,
            json={"booking_id": booking_id, "gateway_event_id": gateway_id,
                  "amount": str(seat["list_fare"]), "simulate_success": True})
        assert confirmed.status_code == 200 and confirmed.json()["booking_status"] == "CONFIRMED", \
            f"simulated confirmation returned {confirmed.status_code}"
        booking_list = await client.get("/api/passenger/bookings", headers=headers)
        assert booking_list.status_code == 200
        assert any(int(row["booking_id"]) == booking_id for row in booking_list.json()["items"])

        mongo_events = {}
        with mongo_client() as client_db:
            db = client_db[os.getenv("MONGODB_DATABASE", "safarlink")]
            mongo_events = {
                "booking_activity": db["Booking_Activity"].count_documents({"booking_id": booking_id}),
                "payment_event": db["Payment_Event"].count_documents({"booking_id": booking_id}),
            }
        assert mongo_events["booking_activity"] > 0 and mongo_events["payment_event"] > 0, \
            "SQL booking/payment events did not synchronize to MongoDB"

        cancelled = await client.post(
            f"/api/passenger/bookings/{booking_id}/cancel", headers=headers
        )
        assert cancelled.status_code == 200, f"cancel returned {cancelled.status_code}"
        assert cancelled.json()["refund"]["status"] == "SUCCEEDED"
        return {"all_twelve_searches_found_trip": len(search_checks) == 12,
                "search_checks": search_checks,
                "trip_id": trip["trip_id"], "available_seat": seat["seat_label"],
                "fare_pkr": str(seat["list_fare"]), "hold_status": held.status_code,
                "confirm_status": confirmed.status_code, "booking_id": booking_id,
                "booking_visible_in_history": True, "mongo_events": mongo_events,
                "cancel_status": cancelled.status_code,
                "refund_status": cancelled.json()["refund"]["status"]}, booking_id


def main() -> None:
    load_environment()
    if not os.getenv("PASSENGER_DEMO_ID"):
        raise RuntimeError("Set PASSENGER_DEMO_ID in the private .env before UI/API demo verification")
    trips = seeded_trips()
    if len(trips) != 12:
        raise RuntimeError("Expected twelve seeded trips before verification")
    trip = trips[0]
    before = database_counts()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--no-access-log"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT,
    )
    booking_holder = {"id": None}
    try:
        async def wait_ready():
            async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=2) as client:
                for _ in range(60):
                    try:
                        if (await client.get("/health")).status_code == 200:
                            return
                    except Exception:
                        pass
                    await asyncio.sleep(0.25)
            raise TimeoutError("temporary API did not become ready")

        asyncio.run(wait_ready())
        flow, booking_id = asyncio.run(run_flow(
            trips, f"http://127.0.0.1:{port}",
            lambda value: booking_holder.__setitem__("id", value),
        ))
        result = {"status": "passed", "trip": trip, "booking_flow": flow,
                  "records_before_test": before}
    finally:
        try:
            cleanup_booking(booking_holder["id"])
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    result["records_after_test"] = database_counts()
    result["temporary_booking_removed"] = result["records_after_test"] == before
    if not result["temporary_booking_removed"]:
        result["status"] = "failed"
        raise RuntimeError("Temporary booking test changed database counts after cleanup")
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "trip_id": trip["trip_id"],
                      "origin": trip["origin"], "destination": trip["destination"],
                      "departure_date": trip["departure_date"],
                      "booking_and_refund_verified": True,
                      "dataset_counts_unchanged_by_test": result["temporary_booking_removed"]}, indent=2))


if __name__ == "__main__":
    main()
