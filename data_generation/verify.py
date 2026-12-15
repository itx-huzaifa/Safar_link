"""Read-only, full-dataset integrity checks against actual SQL and MongoDB data."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import time

from backend.app.database import mongo_client, sqlserver_connection
from data_generation.common import COLLECTIONS, COUNTS, DEFAULT_OUTPUT, REGIONS, TABLES, checked_manifest, save_json
from data_generation.load import documents, sql_fingerprint, versions
from scripts.infra_common import ROOT, TOPOLOGY, mongo_script
from scripts.initialize_schema import application_database


CHECKS = {
    "foreign_key_orphans": """
      SELECT SUM(n) FROM (
        SELECT COUNT_BIG(*) n FROM dbo.Route_Segment s LEFT JOIN dbo.Route r ON s.route_id=r.route_id WHERE r.route_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Route_Segment s LEFT JOIN dbo.Terminal t ON s.from_terminal_id=t.terminal_id WHERE t.terminal_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Route_Segment s LEFT JOIN dbo.Terminal t ON s.to_terminal_id=t.terminal_id WHERE t.terminal_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Trip t LEFT JOIN dbo.Route r ON t.route_id=r.route_id WHERE r.route_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Trip t LEFT JOIN dbo.Bus b ON t.bus_id=b.bus_id WHERE b.bus_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Trip_Seat s LEFT JOIN dbo.Trip t ON s.trip_id=t.trip_id WHERE t.trip_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Booking b LEFT JOIN dbo.Passenger p ON b.passenger_id=p.passenger_id WHERE p.passenger_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Booking b LEFT JOIN dbo.Trip_Seat s ON b.trip_id=s.trip_id AND b.seat_no=s.seat_no WHERE s.trip_id IS NULL
        UNION ALL SELECT COUNT_BIG(*) FROM dbo.Payment p LEFT JOIN dbo.Booking b ON p.booking_id=b.booking_id WHERE b.booking_id IS NULL
      ) x""",
    "simultaneous_active_double_bookings": """SELECT COUNT_BIG(*) FROM (
        SELECT trip_id,seat_no FROM dbo.Booking WHERE released_at IS NULL GROUP BY trip_id,seat_no HAVING COUNT(*)>1) x""",
    "overlapping_seat_allocation_histories": """SELECT COUNT_BIG(*) FROM dbo.Booking a JOIN dbo.Booking b
        ON a.trip_id=b.trip_id AND a.seat_no=b.seat_no AND a.booking_id<b.booking_id
        WHERE a.created_at<COALESCE(b.released_at,CAST('9999-12-31' AS datetime2))
        AND b.created_at<COALESCE(a.released_at,CAST('9999-12-31' AS datetime2))""",
    "invalid_seat_capacity": """SELECT COUNT_BIG(*) FROM (SELECT trip_id FROM dbo.Trip_Seat
        GROUP BY trip_id HAVING COUNT(*)<>40 OR MIN(seat_no)<>1 OR MAX(seat_no)<>40) x""",
    "bus_timetable_overlaps": """SELECT COUNT_BIG(*) FROM (SELECT departure_at,
        LAG(arrival_at) OVER(PARTITION BY bus_id ORDER BY departure_at) previous_arrival FROM dbo.Trip) x
        WHERE departure_at<previous_arrival""",
    "passenger_journey_overlaps": """SELECT COUNT_BIG(*) FROM (SELECT t.departure_at,
        LAG(t.arrival_at) OVER(PARTITION BY b.passenger_id ORDER BY t.departure_at) previous_arrival
        FROM dbo.Booking b JOIN dbo.Trip t ON b.trip_id=t.trip_id WHERE b.booking_status='CONFIRMED') x
        WHERE departure_at<previous_arrival""",
    "route_segment_discontinuities": """SELECT COUNT_BIG(*) FROM (SELECT segment_no,to_terminal_id,
        ROW_NUMBER() OVER(PARTITION BY route_id ORDER BY segment_no) expected,
        LEAD(from_terminal_id) OVER(PARTITION BY route_id ORDER BY segment_no) next_terminal FROM dbo.Route_Segment) x
        WHERE segment_no<>expected OR (next_terminal IS NOT NULL AND to_terminal_id<>next_terminal)""",
    "trip_duration_mismatches": """SELECT COUNT_BIG(*) FROM dbo.Trip t JOIN
        (SELECT route_id,SUM(planned_minutes) duration FROM dbo.Route_Segment GROUP BY route_id) r ON r.route_id=t.route_id
        WHERE DATEDIFF(minute,t.departure_at,t.arrival_at)<>r.duration""",
    "payment_balance_violations": """SELECT COUNT_BIG(*) FROM dbo.Booking b LEFT JOIN (
        SELECT booking_id,SUM(CASE WHEN operation_kind='CHARGE' AND payment_status='SUCCEEDED' THEN amount ELSE 0 END) charges,
        SUM(CASE WHEN operation_kind='REFUND' AND payment_status='SUCCEEDED' THEN amount ELSE 0 END) refunds
        FROM dbo.Payment GROUP BY booking_id) p ON b.booking_id=p.booking_id
        WHERE COALESCE(p.refunds,0)>COALESCE(p.charges,0) OR COALESCE(p.charges,0)>b.quoted_fare
        OR (b.booking_status='CONFIRMED' AND (p.charges<>b.quoted_fare OR p.refunds<>0))
        OR (b.booking_status IN ('CANCELLED','EXPIRED') AND COALESCE(p.charges,0)<>COALESCE(p.refunds,0))""",
    "invalid_payment_transition_times": """SELECT COUNT_BIG(*) FROM dbo.Payment p JOIN dbo.Booking b ON p.booking_id=b.booking_id
        WHERE p.created_at<b.created_at
        OR (p.payment_status='SUCCEEDED' AND p.operation_kind='CHARGE' AND (b.confirmed_at IS NULL OR p.settled_at>b.confirmed_at))
        OR (p.operation_kind='REFUND' AND (b.cancelled_at IS NULL OR p.created_at<b.cancelled_at))""",
    "booking_events_after_departure": """SELECT COUNT_BIG(*) FROM dbo.Booking b JOIN dbo.Trip t ON b.trip_id=t.trip_id
        WHERE b.created_at>=t.departure_at OR b.confirmed_at>=t.departure_at OR b.cancelled_at>=t.departure_at OR b.released_at>=t.departure_at""",
    "duplicate_gateway_authoritative_operations": """SELECT COUNT_BIG(*) FROM (SELECT gateway_provider,gateway_event_id
        FROM dbo.Payment WHERE gateway_event_id IS NOT NULL GROUP BY gateway_provider,gateway_event_id HAVING COUNT(*)>1) x""",
    "disabled_or_untrusted_constraints": """SELECT SUM(n) FROM (
        SELECT COUNT_BIG(*) n FROM sys.foreign_keys WHERE is_disabled=1 OR is_not_trusted=1
        UNION ALL SELECT COUNT_BIG(*) FROM sys.check_constraints WHERE is_disabled=1 OR is_not_trusted=1) x""",
}


def verify(directory: Path, output: Path):
    began = time.perf_counter()
    manifest = checked_manifest(directory)
    result = {"captured_at": datetime.now(timezone.utc).isoformat(), "group_number": manifest["group_number"],
              "status": "verifying", "checks": {}, "counts": {}, "regional_distribution": {}}

    def require(label, condition, detail):
        result["checks"][label] = {"passed": bool(condition), "actual": detail}
        result["stage"] = label
        save_json(output, result)
        if not condition:
            raise ValueError(f"Dataset verification failed: {label}")

    with sqlserver_connection(database=application_database(), timeout=120) as connection:
        cursor = connection.cursor()
        for table in TABLES:
            actual = sql_fingerprint(cursor, table)
            result["counts"][table] = actual["count"]
            require(table + "_content", actual == {"count": COUNTS[table], "sha256": manifest["sha256"][table + ".jsonl"]}, actual)
        for name, sql in CHECKS.items():
            cursor.execute(sql)
            count = cursor.fetchone()[0]
            require(name, count == 0, count)
        # Database-wide DBCC on SQL Server 2022 CU22 can raise error 446 when
        # reporting mixed default/BIN2 collations. Constraint-scoped DBCC keeps
        # the intended case-sensitive schema and still checks every FK/CHECK.
        cursor.execute("SELECT name FROM sys.check_constraints UNION ALL SELECT name FROM sys.foreign_keys")
        constraint_names = [row[0] for row in cursor.fetchall()]
        violations = []
        for constraint in constraint_names:
            cursor.execute("DBCC CHECKCONSTRAINTS (%s) WITH ALL_ERRORMSGS", (constraint,))
            if cursor.description:
                violations.extend(cursor.fetchall())
        require("dbcc_checkconstraints", not violations and len(constraint_names) == 46,
                {"constraints_checked": len(constraint_names), "violations": len(violations),
                 "method": "constraint-scoped DBCC avoids database-wide mixed-collation reporting error 446"})
        booking_versions, payment_versions = versions(cursor, "Booking"), versions(cursor, "Payment")
        cursor.execute("""SELECT b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.booking_status,
            b.created_at,b.confirmed_at,b.cancelled_at,b.released_at,r.owner_region,t.arrival_at,t.trip_status
            FROM dbo.Booking b JOIN dbo.Trip t ON b.trip_id=t.trip_id JOIN dbo.Route r ON t.route_id=r.route_id""")
        bookings = {row[0]: row for row in cursor.fetchall()}
        cursor.execute("SELECT payment_id,booking_id,operation_kind,amount,payment_status,gateway_provider,gateway_event_id,settled_at FROM dbo.Payment")
        payments = {row[0]: row for row in cursor.fetchall()}
        cursor.execute("SELECT booking_status,COUNT_BIG(*) FROM dbo.Booking GROUP BY booking_status")
        result["booking_statuses"] = dict(cursor.fetchall())
        cursor.execute("SELECT operation_kind,payment_status,COUNT_BIG(*),SUM(amount) FROM dbo.Payment GROUP BY operation_kind,payment_status ORDER BY operation_kind,payment_status")
        result["payment_totals_pkr"] = [{"kind": row[0], "status": row[1], "count": row[2], "amount": str(row[3])} for row in cursor.fetchall()]
        cursor.execute("SELECT passenger_id,COUNT_BIG(*) FROM dbo.Booking GROUP BY passenger_id")
        passenger_counts = Counter(dict(cursor.fetchall()))
        hot_count = math.ceil(50_000 * 0.01)
        hottest = passenger_counts.most_common(hot_count)
        sql_skew = sum(count for _, count in hottest) / COUNTS["Booking"]
        require("booking_skew_top_one_percent", len(passenger_counts) == 50_000 and abs(sql_skew - 0.4) <= 0.005,
                {"business_key": "Passenger.passenger_id", "key_universe": 50_000, "top_keys": hot_count,
                 "top_key_bookings": sum(count for _, count in hottest), "percentage": sql_skew * 100})
        for table, query in {
            "Passenger": "SELECT home_region,COUNT_BIG(*) FROM dbo.Passenger GROUP BY home_region",
            "Bus": "SELECT home_region,COUNT_BIG(*) FROM dbo.Bus GROUP BY home_region",
            "Terminal": "SELECT region,COUNT_BIG(*) FROM dbo.Terminal GROUP BY region",
            "Route": "SELECT owner_region,COUNT_BIG(*) FROM dbo.Route GROUP BY owner_region",
            "Route_Segment": "SELECT r.owner_region,COUNT_BIG(*) FROM dbo.Route_Segment s JOIN dbo.Route r ON s.route_id=r.route_id GROUP BY r.owner_region",
            "Trip": "SELECT r.owner_region,COUNT_BIG(*) FROM dbo.Trip t JOIN dbo.Route r ON t.route_id=r.route_id GROUP BY r.owner_region",
            "Trip_Seat": "SELECT r.owner_region,COUNT_BIG(*) FROM dbo.Trip_Seat s JOIN dbo.Trip t ON s.trip_id=t.trip_id JOIN dbo.Route r ON t.route_id=r.route_id GROUP BY r.owner_region",
            "Booking": "SELECT r.owner_region,COUNT_BIG(*) FROM dbo.Booking b JOIN dbo.Trip t ON b.trip_id=t.trip_id JOIN dbo.Route r ON t.route_id=r.route_id GROUP BY r.owner_region",
            "Payment": "SELECT r.owner_region,COUNT_BIG(*) FROM dbo.Payment p JOIN dbo.Booking b ON p.booking_id=b.booking_id JOIN dbo.Trip t ON b.trip_id=t.trip_id JOIN dbo.Route r ON t.route_id=r.route_id GROUP BY r.owner_region",
        }.items():
            cursor.execute(query)
            result["regional_distribution"][table] = dict(cursor.fetchall())
    with mongo_client() as client:
        database = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
        activity_passengers, errors = Counter(), Counter()
        holds, endings = {}, {}
        late_ids, duplicate_ids, out_of_order_ids = set(), set(), set()
        observations = {}
        for name in COLLECTIONS:
            count = database[name].count_documents({})
            result["counts"][name] = count
            require(name + "_count", count == COUNTS[name], count)
            # Full document equality in 1,000-document batches: checks every
            # generated attribute, not a sample, against the stored artifact.
            from data_generation.common import batches
            for batch in batches(documents(directory / (name + ".jsonl"), name, booking_versions, payment_versions)):
                query = {"$or": [{"region": region, "_id": {"$in": [doc["_id"] for doc in batch if doc["region"] == region]}}
                                 for region in {doc["region"] for doc in batch}]}
                actual = {(doc["region"], doc["_id"]): doc for doc in database[name].find(query)}
                errors[name + "_content"] += sum(actual.get((doc["region"], doc["_id"])) != doc for doc in batch)
            regions = Counter()
            # Independent checks use live SQL relationships and document values.
            for doc in database[name].find({}):
                booking = bookings.get(doc["booking_id"])
                if booking is None:
                    errors["missing_sql_booking"] += 1
                    continue
                regions[doc["region"]] += 1
                errors["wrong_region"] += doc["region"] != booking[9]
                if name == "Booking_Activity":
                    activity_passengers[booking[1]] += 1
                    kind = doc["activity_type"]
                    expected_time = {"HOLD_CREATED": booking[5], "BOOKING_CONFIRMED": booking[6],
                                     "BOOKING_CANCELLED": booking[7], "HOLD_EXPIRED": booking[8]}[kind]
                    errors["invalid_activity_transition"] += expected_time is None or doc["occurred_at"] != expected_time
                    errors["wrong_seat"] += doc["details"]["seat_no"] != booking[3]
                    errors["wrong_passenger_actor"] += doc["actor"]["reference"] != f"passenger:{booking[1]}"
                    context = doc["details"]["context"]
                    observed = context["observed_at"]
                    if observed - doc["occurred_at"] >= timedelta(hours=24):
                        late_ids.add((name, doc["_id"]))
                    item = (observed, doc["_id"], context["delivery_sequence"])
                    if kind == "HOLD_CREATED":
                        holds[doc["booking_id"]] = item
                    else:
                        endings[doc["booking_id"]] = item
                    errors["activity_rowversion_mismatch"] += doc["source_version"] != booking_versions[doc["booking_id"]]
                elif name == "Payment_Event":
                    payment = payments.get(doc["payment_id"])
                    if payment is None:
                        errors["missing_sql_payment"] += 1
                        continue
                    errors["payment_reference_or_amount_mismatch"] += (
                        doc["booking_id"] != payment[1] or doc["operation_kind"] != payment[2]
                        or doc["amount"].to_decimal() != payment[3] or doc["status"] != payment[4]
                        or doc["gateway"]["provider"] != payment[5] or doc["gateway"]["event_id"] != payment[6]
                        or doc["occurred_at"] != payment[7] or doc["source_version"] != payment_versions[payment[0]])
                    observations[doc["_id"]] = (payment[0], doc["gateway"]["metadata"])
                else:
                    errors["review_eligibility_or_reference_mismatch"] += (
                        doc["passenger_id"] != booking[1] or doc["trip_id"] != booking[2]
                        or booking[4] != "CONFIRMED" or booking[11] != "COMPLETED" or doc["created_at"] < booking[10])
            result["regional_distribution"][name] = dict(regions)
            validator = json.loads((ROOT / "mongodb/validators.json").read_text())[name]
            invalid = database[name].count_documents({"$nor": [validator]})
            require(name + "_document_validation", invalid == 0, {"invalid_documents": invalid})
        for booking_id, ending in endings.items():
            hold = holds.get(booking_id)
            if hold and ending[0] < hold[0]:
                out_of_order_ids.add(("Booking_Activity", hold[1]))
                errors["wrong_out_of_order_delivery_sequence"] += ending[2] >= hold[2]
        for identifier, (payment_id, metadata) in observations.items():
            original = metadata.get("duplicate_of")
            if original:
                reference = observations.get(original)
                errors["invalid_duplicate_delivery"] += reference is None or reference[0] != payment_id or reference[1]["delivery_id"] == metadata["delivery_id"]
                duplicate_ids.add(("Payment_Event", identifier))
        for name, errors_count in errors.items():
            require(name, errors_count == 0, errors_count)
        top = activity_passengers.most_common(hot_count)
        skew = sum(count for _, count in top) / COUNTS["Booking_Activity"]
        require("activity_skew_top_one_percent", len(activity_passengers) == 50_000 and abs(skew - 0.4) <= 0.005,
                {"business_key": "SQL passenger joined through booking_id", "key_universe": 50_000,
                 "top_keys": hot_count, "top_key_activities": sum(count for _, count in top), "percentage": skew * 100})
        irregular = late_ids | duplicate_ids | out_of_order_ids
        percentage = len(irregular) / sum(COUNTS.values()) * 100
        require("irregular_records_complete_dataset", percentage >= 5,
                {"late_observations_24h_or_more": len(late_ids), "distinct_duplicate_gateway_deliveries": len(duplicate_ids),
                 "out_of_order_hold_observations": len(out_of_order_ids), "union_records": len(irregular),
                 "denominator_all_sql_rows_and_mongo_documents": sum(COUNTS.values()), "percentage": percentage,
                 "overlap_policy": "Set union of document IDs, each counted once; no anomalous authoritative SQL payments"})
        physical = list(client.admin.aggregate([{"$shardedDataDistribution": {}},
                        {"$match": {"ns": {"$in": [database.name + "." + name for name in COLLECTIONS]}}}]))
        result["physical_shard_distribution"] = physical
        require("three_physical_collection_distributions", len(physical) == 3, len(physical))
        for item in physical:
            name = item["ns"].split(".")[-1]
            owned = {shard["shardName"]: shard["numOwnedDocuments"] for shard in item["shards"]}
            expected = {shard["shardId"]: result["regional_distribution"][name][shard["zone"]] for shard in TOPOLOGY["shards"]}
            require(name + "_physical_zone_counts", owned == expected, {"actual": owned, "expected": expected,
                    "orphaned_documents": sum(shard["numOrphanedDocs"] for shard in item["shards"])})
            metadata = client.config.collections.find_one({"_id": item["ns"]})
            require(name + "_shard_key", dict(metadata["key"]) == {"region": 1, "_id": 1} and metadata["unique"], dict(metadata["key"]))
            zones = list(client.config.tags.find({"ns": item["ns"]}))
            zone_valid = len(zones) == 3 and {zone["tag"] for zone in zones} == set(REGIONS)
            for zone in zones:
                zone_valid = zone_valid and zone["min"]["region"] == zone["tag"] and zone["max"]["region"] == zone["tag"]
            require(name + "_zone_ranges", zone_valid, [{"zone": zone["tag"], "min_region": zone["min"]["region"], "max_region": zone["max"]["region"]} for zone in zones])
    result["direct_shard_placement"] = mongo_script("mongos", "verify-dataset-placement.js")
    for shard in result["direct_shard_placement"]["primaryPhysicalCounts"]:
        for name, counts in shard["collections"].items():
            expected = {region: result["regional_distribution"][name][region] if region == shard["zone"] else 0 for region in REGIONS}
            require(name + "_" + shard["zone"] + "_physical_rows", counts == expected, counts)
    total = sum(result["counts"].values())
    require("total_records", total == sum(COUNTS.values()), total)
    result.update(total_records=total, verification_seconds=time.perf_counter() - began, status="passed")
    save_json(output, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--output", type=Path, default=Path("evidence/phase4_verification.json"))
    args = parser.parse_args()
    try:
        result = verify(args.input, args.output)
    except Exception as error:
        failure = {"status": "failed", "error_type": type(error).__name__, "message": "Read-only verification failed; inspect the recorded checks and database state privately."}
        save_json(args.output.with_name(args.output.stem + "_failure.json"), failure)
        print(json.dumps(failure))
        raise SystemExit(1) from None
    print(json.dumps({key: result[key] for key in ("status", "total_records", "counts", "verification_seconds")}, indent=2))


if __name__ == "__main__":
    main()
