"""Exercise one real hold/confirm flow with isolated SQL and Mongo records."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from uuid import UUID, uuid4

from httpx2 import AsyncClient

from backend.app.database import mongo_client, sqlserver_connection
from scripts.initialize_schema import application_database

EVIDENCE = Path("evidence/phase9/api_e2e.json")


def prepare_fixture():
    token = uuid4().hex
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with sqlserver_connection(database=application_database(), timeout=120) as conn:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT TOP (1) passenger_id FROM dbo.Passenger ORDER BY passenger_id")
            passenger_id = int(cur.fetchone()["passenger_id"])
            cur.execute("INSERT dbo.Bus(registration_no,vehicle_label,service_class,home_region,operational_status) OUTPUT INSERTED.bus_id VALUES(%s,%s,'STANDARD','Lahore','ACTIVE')",
                        (f"P9-{token[:12]}", "Phase 9 isolated API test"))
            bus_id = int(cur.fetchone()["bus_id"])
            cur.execute("INSERT dbo.Terminal(terminal_code,terminal_name,region,address) OUTPUT INSERTED.terminal_id VALUES(%s,%s,'Lahore','Temporary test terminal')",
                        (f"P9A-{token[:10]}", "Phase 9 test origin"))
            terminal_a = int(cur.fetchone()["terminal_id"])
            cur.execute("INSERT dbo.Terminal(terminal_code,terminal_name,region,address) OUTPUT INSERTED.terminal_id VALUES(%s,%s,'Islamabad','Temporary test terminal')",
                        (f"P9B-{token[:10]}", "Phase 9 test destination"))
            terminal_b = int(cur.fetchone()["terminal_id"])
            cur.execute("INSERT dbo.Route(route_code,route_name,owner_region,route_status) OUTPUT INSERTED.route_id VALUES(%s,'Phase 9 isolated API route','Lahore','ACTIVE')",
                        (f"P9R-{token[:10]}",))
            route_id = int(cur.fetchone()["route_id"])
            cur.execute("INSERT dbo.Route_Segment(route_id,segment_no,from_terminal_id,to_terminal_id,distance_km,planned_minutes) VALUES(%s,1,%s,%s,375,300)",
                        (route_id, terminal_a, terminal_b))
            departure = now + timedelta(days=3)
            cur.execute("INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at,trip_status) OUTPUT INSERTED.trip_id VALUES(%s,%s,%s,%s,'SCHEDULED')",
                        (route_id, bus_id, departure, departure + timedelta(hours=5)))
            trip_id = int(cur.fetchone()["trip_id"])
            cur.execute("INSERT dbo.Trip_Seat(trip_id,seat_no,seat_label,seat_class,list_fare) VALUES(%s,1,'P9-1','STANDARD',1250.00),(%s,2,'P9-2','STANDARD',1250.00)", (trip_id, trip_id))
        conn.commit()
    return {"passenger_id": passenger_id, "bus_id": bus_id, "terminal_ids": [terminal_a, terminal_b],
            "route_id": route_id, "trip_id": trip_id, "token": token}


async def exercise(fixture, base_url):
    headers = {"Authorization": f"Bearer {os.environ['PASSENGER_API_TOKEN']}"}
    admin_headers = {"Authorization": f"Bearer {os.environ['ADMIN_API_TOKEN']}"}
    async with AsyncClient(base_url=base_url, timeout=15) as client:
        search = await client.get("/api/passenger/trips/search", params={
            "origin": "Phase 9 test origin", "destination": "Phase 9 test destination",
            "departure_date": (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()}, headers=headers)
        assert search.status_code == 200, search.text
        assert any(row["trip_id"] == fixture["trip_id"] for row in search.json()["items"])
        seats = await client.get(f"/api/passenger/trips/{fixture['trip_id']}/seats", headers=headers)
        assert seats.status_code == 200 and seats.json()["items"][0]["seat_status"] == "AVAILABLE"
        held = await client.post("/api/passenger/bookings/hold", json={"trip_id": fixture["trip_id"], "seat_no": 1}, headers=headers)
        assert held.status_code == 201, held.text
        booking = held.json()["booking"]
        confirmed = await client.post("/api/passenger/bookings/confirm", json={
            "booking_id": booking["booking_id"], "gateway_event_id": f"p9-{fixture['token']}",
            "amount": "1250.00", "simulate_success": True}, headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["booking_status"] == "CONFIRMED"
        listing = await client.get("/api/passenger/bookings", headers=headers)
        assert listing.status_code == 200
        assert any(row["booking_id"] == booking["booking_id"] and row["payment_summary"] == "PAID" for row in listing.json()["items"])
        cancelled = await client.post(f"/api/passenger/bookings/{booking['booking_id']}/cancel", headers=headers)
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["refund"]["status"] == "SUCCEEDED"
        second_hold = await client.post("/api/passenger/bookings/hold", json={"trip_id": fixture["trip_id"], "seat_no": 2}, headers=headers)
        assert second_hold.status_code == 201, second_hold.text
        second_booking = second_hold.json()["booking"]
        second_confirm = await client.post("/api/passenger/bookings/confirm", json={
            "booking_id": second_booking["booking_id"], "gateway_event_id": f"p9-review-{fixture['token']}",
            "amount": "1250.00", "simulate_success": True}, headers=headers)
        assert second_confirm.status_code == 200, second_confirm.text
        final_listing = await client.get("/api/passenger/bookings", headers=headers)
        assert any(row["booking_id"] == booking["booking_id"] and row["payment_summary"] == "REFUNDED" for row in final_listing.json()["items"])
        admin_paths = ["/api/admin/analytics", "/api/admin/buses?page=1&page_size=2",
                       "/api/admin/routes?page=1&page_size=2", "/api/admin/trips?page=1&page_size=2",
                       "/api/admin/passengers?page=1&page_size=2", "/api/admin/bookings?page=1&page_size=2",
                       "/api/admin/mongodb/health", "/api/admin/outbox/status", "/api/admin/lab/evidence"]
        admin_statuses = {}
        for path in admin_paths:
            response = await client.get(path, headers=admin_headers)
            assert response.status_code == 200, f"{path}: {response.text}"
            admin_statuses[path] = response.status_code
        retry = await client.post("/api/admin/mongodb/outbox/retry", headers=admin_headers)
        assert retry.status_code == 200, retry.text
        admin_statuses["/api/admin/mongodb/outbox/retry"] = retry.status_code
        return {"trip_search": search.status_code, "available_seat": seats.json()["items"][0],
                "hold": {"status_code": held.status_code, "booking_id": booking["booking_id"], "event_sync": held.json()["event_sync"]},
                "confirm": confirmed.json(), "passenger_booking_visible": True,
                "cancel_and_refund": cancelled.json(), "refunded_booking_visible": True,
                "second_confirmed_booking_id": second_booking["booking_id"], "admin_endpoint_statuses": admin_statuses}


def mark_trip_completed(fixture):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with sqlserver_connection(database=application_database(), timeout=120) as conn, conn.cursor() as cur:
        cur.execute("UPDATE dbo.Trip SET departure_at=%s,arrival_at=%s,trip_status='COMPLETED' WHERE trip_id=%s",
                    (now - timedelta(hours=4), now - timedelta(hours=1), fixture["trip_id"]))
        conn.commit()


async def submit_review(fixture, booking_id, base_url):
    headers = {"Authorization": f"Bearer {os.environ['PASSENGER_API_TOKEN']}"}
    async with AsyncClient(base_url=base_url, timeout=15) as client:
        response = await client.post("/api/passenger/reviews", headers=headers, json={
            "booking_id": booking_id, "rating": 5, "title": "Phase 10 interface test",
            "text": "Temporary review submitted through the passenger API.", "tags": ["CLEAN", "PUNCTUAL"],
            "aspects": {"cleanliness": 5, "punctuality": 5}, "idempotency_key": str(UUID(hex=fixture["token"]))})
        assert response.status_code == 201, response.text
        return response.json()


def cleanup(fixture, booking_id=None, review_id=None):
    event_docs = []
    with sqlserver_connection(database=application_database(), timeout=120) as conn:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT booking_id FROM dbo.Booking WHERE trip_id=%s", (fixture["trip_id"],))
            booking_ids = [int(row["booking_id"]) for row in cur.fetchall()]
            if booking_id and booking_id not in booking_ids:
                booking_ids.append(booking_id)
            if booking_ids:
                cur.execute("SELECT event_id,collection_name,payload FROM dbo.ApiEventOutbox")
                from bson import json_util
                for row in cur.fetchall():
                    doc = json_util.loads(row["payload"])
                    if int(doc.get("booking_id", -1)) in booking_ids:
                        event_docs.append((row["collection_name"], row["event_id"]))
                for current_id in booking_ids:
                    cur.execute("DECLARE @cancelled_at datetime2(3)=SYSUTCDATETIME(); UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=@cancelled_at,released_at=@cancelled_at WHERE booking_id=%s AND booking_status IN ('HELD','CONFIRMED')", (current_id,))
                    cur.execute("DELETE dbo.Payment WHERE booking_id=%s", (current_id,))
                    cur.execute("DELETE dbo.Booking WHERE booking_id=%s", (current_id,))
                for _, event_id in event_docs:
                    cur.execute("DELETE dbo.ApiEventOutbox WHERE event_id=%s", (event_id,))
            cur.execute("DELETE dbo.Trip_Seat WHERE trip_id=%s", (fixture["trip_id"],))
            cur.execute("DELETE dbo.Trip WHERE trip_id=%s", (fixture["trip_id"],))
            cur.execute("DELETE dbo.Route_Segment WHERE route_id=%s", (fixture["route_id"],))
            cur.execute("DELETE dbo.Route WHERE route_id=%s", (fixture["route_id"],))
            cur.execute("DELETE dbo.Bus WHERE bus_id=%s", (fixture["bus_id"],))
            cur.execute("DELETE dbo.Terminal WHERE terminal_id IN (%s,%s)", tuple(fixture["terminal_ids"]))
        conn.commit()
    if event_docs:
        with mongo_client() as client:
            db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
            for collection, event_id in event_docs:
                db[collection].delete_one({"_id": event_id})
    if review_id:
        with mongo_client() as client:
            client[os.getenv("MONGODB_DATABASE", "safarlink")]["Passenger_Review"].delete_one({"_id": review_id})


def main():
    fixture = prepare_fixture()
    booking_id = None
    review_id = None
    os.environ["PASSENGER_API_TOKEN"] = secrets.token_urlsafe(32)
    os.environ["PASSENGER_DEMO_ID"] = str(fixture["passenger_id"])
    os.environ["ADMIN_API_TOKEN"] = secrets.token_urlsafe(32)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    process = None
    try:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app.main:app",
                                     "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=Path(__file__).resolve().parents[1])
        base_url = f"http://127.0.0.1:{port}"
        async def wait_ready():
            async with AsyncClient(base_url=base_url, timeout=1) as client:
                for _ in range(60):
                    try:
                        response = await client.get("/health")
                        if response.status_code == 200:
                            return
                    except Exception:
                        pass
                    await asyncio.sleep(0.25)
            raise TimeoutError("temporary FastAPI process did not become ready")
        asyncio.run(wait_ready())
        result = asyncio.run(exercise(fixture, base_url))
        booking_id = result["hold"]["booking_id"]
        mark_trip_completed(fixture)
        review = asyncio.run(submit_review(fixture, result["second_confirmed_booking_id"], base_url))
        review_id = review["review_id"]
        result["review_submission"] = review
        with mongo_client() as client:
            db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
            result["mongo_events_visible"] = {
                "booking_activity": db["Booking_Activity"].count_documents({"booking_id": {"$in": [booking_id, result["second_confirmed_booking_id"]]}}),
                "payment_event": db["Payment_Event"].count_documents({"booking_id": {"$in": [booking_id, result["second_confirmed_booking_id"]]}}),
                "review": db["Passenger_Review"].count_documents({"_id": review_id}),
            }
        assert result["mongo_events_visible"] == {"booking_activity": 5, "payment_event": 3, "review": 1}
        result.update(status="passed", cleanup="temporary SQL rows and associated Mongo events removed")
    finally:
        if process:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=5)
        cleanup(fixture, booking_id, review_id)
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(result, indent=2, default=str) + "\n")
    print(json.dumps({"status": result["status"], "booking_id": result["hold"]["booking_id"],
                      "mongo_events_visible": result["mongo_events_visible"], "admin_paths_checked": len(result["admin_endpoint_statuses"]),
                      "review_status": result["review_submission"]["status"], "cleanup": result["cleanup"]}, indent=2))


if __name__ == "__main__":
    main()
