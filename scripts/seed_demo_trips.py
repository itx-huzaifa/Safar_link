"""Idempotently add twelve bookable trips for the next seven UTC dates.

The seed reuses the generated routes, active buses, and a bus's existing seat
manifest. It inserts only new Trip and Trip_Seat rows; it never updates or
deletes existing records. A trip is identified on reruns by route and its
fixed UTC departure timestamp.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path

from backend.app.database import load_environment, mongo_client, sqlserver_connection
from scripts.initialize_schema import application_database

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "phase11" / "demo_trips.json"
DEPARTURE_UTC = time(12, 0)

# The selected existing routes provide journeys in every direction between
# Lahore, Islamabad, and Karachi. Two trips are scheduled on each of seven days.
SCHEDULE = (
    ("SYN-R01", 1), ("SYN-R02", 1),
    ("SYN-R03", 2), ("SYN-R04", 2),
    ("SYN-R05", 3), ("SYN-R06", 3),
    ("SYN-R07", 4), ("SYN-R08", 4),
    ("SYN-R09", 5), ("SYN-R10", 6),
    ("SYN-R11", 7), ("SYN-R12", 7),
)
SQL_TABLES = ("Passenger", "Bus", "Terminal", "Route", "Route_Segment", "Trip",
              "Trip_Seat", "Booking", "Payment")
MONGO_COLLECTIONS = ("Booking_Activity", "Payment_Event", "Passenger_Review")


def database_counts() -> dict:
    with sqlserver_connection(database=application_database(), timeout=120) as conn, conn.cursor() as cur:
        sql = {}
        for table in SQL_TABLES:
            cur.execute(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")
            sql[table] = int(cur.fetchone()[0])
    with mongo_client() as client:
        db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
        mongo = {name: int(db[name].count_documents({})) for name in MONGO_COLLECTIONS}
    return {"sql": sql, "sql_total": sum(sql.values()), "mongo": mongo,
            "mongo_total": sum(mongo.values()), "total": sum(sql.values()) + sum(mongo.values())}


def trip_dates(today: date | None = None) -> list[date]:
    """Return tomorrow through seven days from today, inclusive."""
    start = today or datetime.now(timezone.utc).date()
    return [start + timedelta(days=offset) for offset in range(1, 8)]


def seed() -> dict:
    load_environment()
    targets = []
    buses_used_this_run: set[int] = set()
    first_day = datetime.now(timezone.utc).date()
    counts_before = database_counts()
    with sqlserver_connection(database=application_database(), timeout=120) as conn:
        try:
            with conn.cursor(as_dict=True) as cur:
                for route_code, day_offset in SCHEDULE:
                    departure = datetime.combine(
                        first_day + timedelta(days=day_offset), DEPARTURE_UTC
                    )
                    cur.execute("""SELECT r.route_id,r.route_code,r.route_name,r.owner_region,
                            o.terminal_name origin
                        FROM dbo.Route r
                        JOIN dbo.Route_Segment s ON s.route_id=r.route_id AND s.segment_no=(
                            SELECT MIN(s0.segment_no) FROM dbo.Route_Segment s0 WHERE s0.route_id=r.route_id)
                        JOIN dbo.Terminal o ON o.terminal_id=s.from_terminal_id
                        WHERE r.route_code=%s AND r.route_status='ACTIVE'
                        """, (route_code,))
                    route = cur.fetchone()
                    if not route:
                        raise RuntimeError(f"Required active route is missing: {route_code}")

                    # Get the final route stop for the search endpoint used by the UI.
                    cur.execute("""SELECT TOP (1) d.terminal_name destination
                        FROM dbo.Route_Segment s JOIN dbo.Terminal d ON d.terminal_id=s.to_terminal_id
                        WHERE s.route_id=%s ORDER BY s.segment_no DESC""", (route["route_id"],))
                    route["destination"] = cur.fetchone()["destination"]
                    cur.execute("""SELECT SUM(planned_minutes) minutes
                        FROM dbo.Route_Segment WHERE route_id=%s""", (route["route_id"],))
                    route["planned_minutes"] = int(cur.fetchone()["minutes"])
                    arrival = departure + timedelta(minutes=route["planned_minutes"])

                    # An exact route/departure match is the idempotency key. Do
                    # not alter it; validate that it is already a usable seed.
                    cur.execute("""SELECT t.trip_id,t.bus_id,t.trip_status,
                            COUNT(s.seat_no) seat_count,MIN(s.list_fare) minimum_fare
                        FROM dbo.Trip t LEFT JOIN dbo.Trip_Seat s ON s.trip_id=t.trip_id
                        WHERE t.route_id=%s AND t.departure_at=%s
                        GROUP BY t.trip_id,t.bus_id,t.trip_status""", (route["route_id"], departure))
                    existing = cur.fetchone()
                    if existing:
                        if existing["trip_status"] != "SCHEDULED" or int(existing["seat_count"]) == 0:
                            raise RuntimeError(f"Existing route/departure key is not a usable scheduled trip: {route_code} {departure.date()}")
                        trip_id, bus_id = int(existing["trip_id"]), int(existing["bus_id"])
                        buses_used_this_run.add(bus_id)
                        inserted = False
                    else:
                        cur.execute("""SELECT b.bus_id FROM dbo.Bus b
                            WHERE b.home_region=%s AND b.operational_status='ACTIVE'
                              AND EXISTS (SELECT 1 FROM dbo.Trip_Seat ts
                                JOIN dbo.Trip old ON old.trip_id=ts.trip_id WHERE old.bus_id=b.bus_id)
                              AND NOT EXISTS (SELECT 1 FROM dbo.Trip t
                                WHERE t.bus_id=b.bus_id AND t.trip_status IN ('SCHEDULED','BOARDING')
                                  AND t.departure_at < %s AND t.arrival_at > %s)
                            ORDER BY b.bus_id""",
                            (route["owner_region"], arrival, departure))
                        candidates = cur.fetchall()
                        candidate = next((row for row in candidates
                                          if int(row["bus_id"]) not in buses_used_this_run), None)
                        if candidate is None:
                            raise RuntimeError(f"No active, unoccupied bus with a seat template for {route_code}")
                        bus_id = int(candidate["bus_id"])
                        buses_used_this_run.add(bus_id)
                        cur.execute("""INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at,trip_status)
                            OUTPUT INSERTED.trip_id VALUES(%s,%s,%s,%s,'SCHEDULED')""",
                            (route["route_id"], bus_id, departure, arrival))
                        trip_id = int(cur.fetchone()["trip_id"])
                        cur.execute("""DECLARE @template_trip BIGINT;
                            SELECT TOP (1) @template_trip=t.trip_id
                            FROM dbo.Trip t JOIN dbo.Trip_Seat s ON s.trip_id=t.trip_id
                            WHERE t.bus_id=%s AND t.trip_id<>%s
                            GROUP BY t.trip_id,t.departure_at ORDER BY t.departure_at DESC;
                            INSERT dbo.Trip_Seat(trip_id,seat_no,seat_label,seat_class,list_fare)
                            SELECT %s,seat_no,seat_label,seat_class,list_fare
                            FROM dbo.Trip_Seat WHERE trip_id=@template_trip;""",
                            (bus_id, trip_id, trip_id))
                        if cur.rowcount <= 0:
                            raise RuntimeError(f"No seat inventory copied for {route_code}")
                        inserted = True

                    cur.execute("""SELECT COUNT(*) seat_count,MIN(list_fare) minimum_fare,
                            MAX(list_fare) maximum_fare
                        FROM dbo.Trip_Seat WHERE trip_id=%s""", (trip_id,))
                    inventory = cur.fetchone()
                    if int(inventory["seat_count"]) == 0 or inventory["minimum_fare"] is None:
                        raise RuntimeError(f"Trip has no valid seat fares: {trip_id}")
                    targets.append({
                        "trip_id": trip_id, "route_code": route_code,
                        "route_name": route["route_name"], "origin": route["origin"],
                        "destination": route["destination"], "region": route["owner_region"],
                        "departure_utc": departure.isoformat() + "Z",
                        "arrival_utc": arrival.isoformat() + "Z",
                        "departure_date": departure.date().isoformat(),
                        "bus_id": bus_id, "seat_count": int(inventory["seat_count"]),
                        "minimum_fare_pkr": str(inventory["minimum_fare"]),
                        "maximum_fare_pkr": str(inventory["maximum_fare"]),
                        "created_by_this_run": inserted,
                    })
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    result = {
        "status": "passed", "seeded_at_utc": datetime.now(timezone.utc).isoformat(),
        "trip_count": len(targets), "date_window": [min(x["departure_date"] for x in targets),
                                                       max(x["departure_date"] for x in targets)],
        "new_trips_created": sum(row["created_by_this_run"] for row in targets),
        "repeat_run_existing_trips": sum(not row["created_by_this_run"] for row in targets),
        "counts_before": counts_before,
        "counts_after": database_counts(),
        "trips": targets,
    }
    expected_sql_delta = {name: 0 for name in SQL_TABLES}
    expected_sql_delta["Trip"] = result["new_trips_created"]
    expected_sql_delta["Trip_Seat"] = sum(
        row["seat_count"] for row in targets if row["created_by_this_run"]
    )
    actual_sql_delta = {
        name: result["counts_after"]["sql"][name] - counts_before["sql"][name]
        for name in SQL_TABLES
    }
    if actual_sql_delta != expected_sql_delta or result["counts_after"]["mongo"] != counts_before["mongo"]:
        raise RuntimeError("Unexpected record-count change while seeding demo trips")
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    print(json.dumps(seed(), indent=2))
