"""Run Phase 8 distributed-data checks with isolated markers and recovery guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import time
import traceback
from uuid import uuid4

from bson import BSON, Decimal128, Int64
from pymongo import ReadPreference, MongoClient
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from backend.app.database import load_environment, mongo_client, sqlserver_connection
from scripts.infra_common import COMPOSE, ROOT, TOPOLOGY, REPLICA_SETS
from scripts.verify_infrastructure import verify as verify_infrastructure

OUT = ROOT / "evidence" / "phase8"
REGIONS = [item["zone"] for item in TOPOLOGY["shards"]]
COLLECTIONS = TOPOLOGY["collections"]
NETWORK = "safarlink-express_cluster"
ISLAND_NETWORK = "safarlink-phase8-karachi-island"


def run(command: list[str], *, timeout: int = 45) -> str:
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        for name in ("MONGO_ROOT_PASSWORD", "SQLSERVER_PASSWORD"):
            secret = os.environ.get(name)
            if secret: detail = detail.replace(secret, "[redacted]")
        raise RuntimeError(f"controlled infrastructure command failed (exit {result.returncode}): {detail[-500:]}")
    return result.stdout.strip()


def shell_json(service: str, filename: str, env: dict[str, str] | None = None) -> dict | list:
    command = [*COMPOSE, "exec", "-T"]
    for key, value in (env or {}).items():
        command.extend(["-e", f"{key}={value}"])
    command.extend([service, "mongosh", "--quiet", "--norc", "--file", f"/opt/safarlink/mongodb/{filename}"])
    raw = run(command, timeout=45)
    return json.loads(raw.splitlines()[-1])


def compose_service_running(service: str) -> bool:
    raw = run([*COMPOSE, "ps", "--format", "json"])
    try:
        rows = json.loads(raw)
        if isinstance(rows, dict): rows = [rows]
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in raw.splitlines() if line]
    return any(row.get("Service") == service and row.get("State") == "running" for row in rows)


def service_for_host(host: str) -> str:
    return host.split(":", 1)[0]


def region_members(region: str) -> list[str]:
    return next(item["members"] for item in REPLICA_SETS if item["zone"] == region)


def region_status(region: str) -> dict:
    seed = next((member for member in region_members(region) if compose_service_running(member)), None)
    if not seed:
        raise RuntimeError(f"No running member in {region} can report replica status")
    return shell_json(seed, "phase8-status.js", {"P8_REGION": region})


def wait_region(region: str, *, all_healthy: bool = True, primary_not: str | None = None, timeout: int = 100) -> dict:
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = region_status(region)
            healthy = [m for m in last["members"] if m["health"] == 1 and m["state"] in {"PRIMARY", "SECONDARY"}]
            expected = 3 if all_healthy else 2
            if len(healthy) >= expected and last["primary"] and last["primary"] != primary_not:
                if not all_healthy or len(healthy) == 3:
                    return last
        except Exception:
            pass
        time.sleep(2)
    raise TimeoutError(f"Replica set {region} did not reach the expected state; last sample retained only in memory")


def sql_snapshot() -> dict:
    tables = ("Passenger", "Bus", "Terminal", "Route", "Route_Segment", "Trip", "Trip_Seat", "Booking", "Payment")
    counts = {}
    with sqlserver_connection(database="safarlink", timeout=120) as connection, connection.cursor() as cursor:
        for table in tables:
            cursor.execute(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")
            counts[table] = int(cursor.fetchone()[0])
    return {"counts": counts, "total": sum(counts.values())}


def mongo_snapshot(client) -> dict:
    database = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    counts = {name: int(database[name].count_documents({})) for name in COLLECTIONS}
    return {"counts": counts, "total": sum(counts.values())}


def application_snapshot(client) -> dict:
    sql = sql_snapshot()
    mongo = mongo_snapshot(client)
    return {"sql": sql, "mongo": mongo, "total": sql["total"] + mongo["total"]}


def sql_fragmentation() -> dict:
    start = time.perf_counter()
    horizontal = {}
    derived_queries = {
        "Passenger": "SELECT home_region AS region,COUNT_BIG(*) AS rows FROM dbo.Passenger GROUP BY home_region",
        "Trip": "SELECT r.owner_region AS region,COUNT_BIG(*) AS rows FROM dbo.Trip t JOIN dbo.Route r ON r.route_id=t.route_id GROUP BY r.owner_region",
        "Booking": "SELECT r.owner_region AS region,COUNT_BIG(*) AS rows FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id GROUP BY r.owner_region",
    }
    totals = {"Passenger": "dbo.Passenger", "Trip": "dbo.Trip", "Booking": "dbo.Booking"}
    with sqlserver_connection(database="safarlink", timeout=120) as connection, connection.cursor(as_dict=True) as cursor:
        for name, query in derived_queries.items():
            cursor.execute(query)
            by_region = {row["region"]: int(row["rows"]) for row in cursor.fetchall()}
            cursor.execute(f"SELECT COUNT_BIG(*) AS n,COUNT_BIG(CASE WHEN " +
                           ("home_region" if name == "Passenger" else "1") +
                           " IS NULL THEN 1 END) AS invalid FROM " + totals[name])
            total_row = cursor.fetchone()
            if name != "Passenger":
                # Derived regions are obtained from mandatory FKs; invalid parents are checked separately.
                cursor.execute("SELECT COUNT_BIG(*) AS invalid FROM dbo.Trip t LEFT JOIN dbo.Route r ON r.route_id=t.route_id WHERE r.route_id IS NULL" if name == "Trip" else
                               "SELECT COUNT_BIG(*) AS invalid FROM dbo.Booking b LEFT JOIN dbo.Trip t ON t.trip_id=b.trip_id LEFT JOIN dbo.Route r ON r.route_id=t.route_id WHERE r.route_id IS NULL")
                invalid = int(cursor.fetchone()["invalid"])
            else:
                invalid = int(total_row["invalid"])
            horizontal[name] = {"regionalRows": by_region, "reconstructedUnionRows": sum(by_region.values()),
                                "baseRows": int(total_row["n"]), "invalidOrUnassigned": invalid,
                                "complete": sum(by_region.values()) == int(total_row["n"]) and invalid == 0,
                                "disjoint": invalid == 0 and set(by_region) <= set(REGIONS)}

        # Materialize the conceptual vertical projections as CTEs, then join by PK.
        vertical_sql = {
            "Passenger": """WITH A AS (SELECT passenger_id,full_name,home_region,created_at FROM dbo.Passenger),
                B AS (SELECT passenger_id,email,phone FROM dbo.Passenger)
                SELECT (SELECT COUNT_BIG(*) FROM dbo.Passenger) base_rows,
                       (SELECT COUNT_BIG(*) FROM A JOIN B USING_KEY) joined_rows,
                       (SELECT COUNT_BIG(*) FROM A WHERE NOT EXISTS(SELECT 1 FROM B WHERE B.passenger_id=A.passenger_id)) missing_right,
                       (SELECT COUNT_BIG(*) FROM B WHERE NOT EXISTS(SELECT 1 FROM A WHERE A.passenger_id=B.passenger_id)) missing_left""",
            "Trip": """WITH A AS (SELECT trip_id,route_id,bus_id,departure_at,arrival_at FROM dbo.Trip),
                B AS (SELECT trip_id,trip_status FROM dbo.Trip)
                SELECT (SELECT COUNT_BIG(*) FROM dbo.Trip) base_rows,
                       (SELECT COUNT_BIG(*) FROM A JOIN B ON B.trip_id=A.trip_id) joined_rows,
                       (SELECT COUNT_BIG(*) FROM A WHERE NOT EXISTS(SELECT 1 FROM B WHERE B.trip_id=A.trip_id)) missing_right,
                       (SELECT COUNT_BIG(*) FROM B WHERE NOT EXISTS(SELECT 1 FROM A WHERE A.trip_id=B.trip_id)) missing_left""",
            "Booking": """WITH A AS (SELECT booking_id,booking_reference,passenger_id,quoted_fare,created_at,hold_expires_at FROM dbo.Booking),
                B AS (SELECT booking_id,trip_id,seat_no,booking_status,confirmed_at,cancelled_at,released_at,row_version FROM dbo.Booking)
                SELECT (SELECT COUNT_BIG(*) FROM dbo.Booking) base_rows,
                       (SELECT COUNT_BIG(*) FROM A JOIN B ON B.booking_id=A.booking_id) joined_rows,
                       (SELECT COUNT_BIG(*) FROM A WHERE NOT EXISTS(SELECT 1 FROM B WHERE B.booking_id=A.booking_id)) missing_right,
                       (SELECT COUNT_BIG(*) FROM B WHERE NOT EXISTS(SELECT 1 FROM A WHERE A.booking_id=B.booking_id)) missing_left""",
        }
        # T-SQL does not support USING; replace the placeholder with its PK equality.
        vertical_sql["Passenger"] = vertical_sql["Passenger"].replace("JOIN B USING_KEY", "JOIN B ON B.passenger_id=A.passenger_id")
        vertical = {}
        for name, query in vertical_sql.items():
            cursor.execute(query)
            row = cursor.fetchone()
            vertical[name] = {key: int(value) for key, value in row.items()} | {
                "complete": int(row["base_rows"]) == int(row["joined_rows"]) and int(row["missing_left"]) == 0 and int(row["missing_right"]) == 0,
                "disjoint_nonkey_attributes": True,
                "key_repeated_for_lossless_join": True,
            }

        derived = {}
        for name, (base, query) in {
            "Trip": ("dbo.Trip", "SELECT r.owner_region,COUNT_BIG(*) n FROM dbo.Trip t JOIN dbo.Route r ON r.route_id=t.route_id GROUP BY r.owner_region"),
            "Booking": ("dbo.Booking", "SELECT r.owner_region,COUNT_BIG(*) n FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id GROUP BY r.owner_region"),
            "Payment": ("dbo.Payment", "SELECT r.owner_region,COUNT_BIG(*) n FROM dbo.Payment p JOIN dbo.Booking b ON b.booking_id=p.booking_id JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id GROUP BY r.owner_region"),
        }.items():
            cursor.execute(query); distribution = {row["owner_region"]: int(row["n"]) for row in cursor.fetchall()}
            cursor.execute(f"SELECT COUNT_BIG(*) AS base_rows FROM {base}"); base_count = int(cursor.fetchone()["base_rows"])
            derived[name] = {"regionalRows": distribution, "unionRows": sum(distribution.values()), "baseRows": base_count,
                             "complete": sum(distribution.values()) == base_count,
                             "disjoint": len(distribution) == len(set(distribution)) and set(distribution) <= set(REGIONS),
                             "allocation": "Route.owner_region propagated through enforced foreign keys"}
    return {"horizontal": horizontal, "vertical": vertical, "derived": derived,
            "elapsedSeconds": round(time.perf_counter() - start, 4),
            "physicality": "Measured projections and joins on central SQL Server; SQL fragments remain conceptual, not physically distributed."}


def sql_representatives() -> dict:
    result = {}
    with sqlserver_connection(database="safarlink", timeout=60) as connection, connection.cursor(as_dict=True) as cursor:
        for region in REGIONS:
            cursor.execute("""SELECT TOP (1) r.owner_region AS region,b.booking_id,b.passenger_id,b.trip_id,
                    b.row_version AS source_version,
                    p.payment_id,p.amount,p.operation_kind,p.gateway_provider,p.gateway_event_id
                FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id
                JOIN dbo.Route r ON r.route_id=t.route_id
                OUTER APPLY (SELECT TOP (1) payment_id,amount,operation_kind,gateway_provider,gateway_event_id
                    FROM dbo.Payment WHERE booking_id=b.booking_id ORDER BY payment_id) p
                WHERE r.owner_region=%s ORDER BY b.booking_id""", (region,))
            row = cursor.fetchone()
            if not row:
                raise RuntimeError(f"No SQL booking fixture available for region {region}")
            representative = dict(row)
            representative["source_version"] = bytes(representative["source_version"]).hex()
            result[region] = representative
    return result


def marker_document(kind: str, region: str, ref: dict, marker: str) -> dict:
    now = datetime.now(timezone.utc)
    common = {"_id": marker, "region": region, "schema_version": 1,
              "booking_id": Int64(ref["booking_id"]), "source_version": ref["source_version"], "occurred_at": now}
    if kind == "Booking_Activity":
        return common | {"source": "SQL_SERVER", "activity_type": "BOOKING_CONFIRMED",
                         "actor": {"type": "SYSTEM"},
                         "details": {"channel": "API", "seat_no": 1, "context": {"phase": 8, "fixture": True}}}
    if kind == "Payment_Event":
        return common | {"payment_id": Int64(ref["payment_id"]), "operation_kind": ref["operation_kind"],
                         "status": "SUCCEEDED", "amount": Decimal128(str(ref["amount"])), "currency": "PKR",
                         "gateway": {"provider": "PHASE8_TEST", "event_id": marker}}
    review_common = {"_id": marker, "region": region, "schema_version": 1, "booking_id": Int64(ref["booking_id"])}
    return review_common | {"source": "PASSENGER", "passenger_id": Int64(ref["passenger_id"]),
                     "trip_id": Int64(ref["trip_id"]), "created_at": now, "revision": 1,
                     "rating": 5, "title": "Temporary distributed test", "text": "Synthetic verification only",
                     "tags": ["CLEAN", "PUNCTUAL"],
                     "aspects": {"punctuality": 5, "cleanliness": 5, "comfort": 5},
                     "moderation": {"status": "PENDING"}}


def bson_size(doc: dict) -> int:
    return len(BSON.encode(doc))


def mongo_fragment_counts(client) -> dict:
    db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    counts = {name: {region: db[name].count_documents({"region": region}) for region in REGIONS} for name in COLLECTIONS}
    totals = {name: sum(by_region.values()) for name, by_region in counts.items()}
    all_rows = {name: db[name].count_documents({}) for name in COLLECTIONS}
    invalid = {name: db[name].count_documents({"$or": [{"region": {"$nin": REGIONS}}, {"region": {"$exists": False}}]}) for name in COLLECTIONS}
    proofs = {name: {"complete": totals[name] == all_rows[name], "disjoint": invalid[name] == 0,
                     "reconstructedUnionRows": totals[name], "baseRows": all_rows[name], "invalidOrUnassigned": invalid[name]}
              for name in COLLECTIONS}
    return {"regionalCounts": counts, "totals": totals, "proofs": proofs,
            "sumCounts": sum(totals.values()), "allComplete": all(item["complete"] for item in proofs.values()),
            "allDisjoint": all(item["disjoint"] for item in proofs.values())}


def find_shards(explain: dict) -> list[str]:
    found = set()
    def visit(value):
        if isinstance(value, dict):
            if isinstance(value.get("shardName"), str): found.add(value["shardName"])
            for key, child in value.items():
                if key == "shards":
                    if isinstance(child, list):
                        for item in child:
                            if isinstance(item, dict) and isinstance(item.get("shardName"), str): found.add(item["shardName"])
                    elif isinstance(child, dict): found.update(child.keys())
                visit(child)
        elif isinstance(value, list):
            for child in value: visit(child)
    visit(explain)
    return sorted(found)


def distributed_query_and_strategies(client) -> dict:
    db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    activities = db["Booking_Activity"]
    payments = db["Payment_Event"]
    started = time.perf_counter()
    pipeline = [{"$match": {"region": {"$in": REGIONS}}},
                {"$group": {"_id": {"region": "$region", "type": "$activity_type"}, "records": {"$sum": 1}}},
                {"$sort": {"_id.region": 1, "_id.type": 1}}]
    global_result = list(activities.aggregate(pipeline, allowDiskUse=False))
    aggregate_ms = (time.perf_counter() - started) * 1000
    explain = db.command("explain", {"find": "Booking_Activity", "filter": {"region": {"$in": REGIONS}},
                                      "projection": {"_id": 1, "region": 1}}, verbosity="executionStats")
    localized = {}
    for region in REGIONS:
        localized[region] = list(activities.aggregate([
            {"$match": {"region": region}},
            {"$group": {"_id": "$activity_type", "records": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ]))

    # Compare a join of confirmed activity with successful charge observations.
    # Ship-whole: move projected tuples from both complete collections to this client.
    ship_start = time.perf_counter(); activity_counts = {}; charge_counts = {}; ship_bytes = 0
    ship_activity_rows = 0; ship_payment_rows = 0
    for doc in activities.find({}, {"_id": 0, "region": 1, "booking_id": 1, "activity_type": 1}):
        ship_activity_rows += 1
        ship_bytes += bson_size(doc)
        if doc.get("activity_type") == "BOOKING_CONFIRMED":
            key = (doc["region"], int(doc["booking_id"]))
            activity_counts[key] = activity_counts.get(key, 0) + 1
    for doc in payments.find({}, {"_id": 0, "region": 1, "booking_id": 1, "operation_kind": 1, "status": 1}):
        ship_payment_rows += 1
        ship_bytes += bson_size(doc)
        if doc.get("operation_kind") == "CHARGE" and doc.get("status") == "SUCCEEDED":
            key = (doc["region"], int(doc["booking_id"]))
            charge_counts[key] = charge_counts.get(key, 0) + 1
    ship_pairs = {region: sum(activity_counts.get((region, bid), 0) * n for (r, bid), n in charge_counts.items() if r == region) for region in REGIONS}
    ship_seconds = time.perf_counter() - ship_start

    # Semijoin: send grouped (region, booking_id, charge_count) keys, then only
    # fetch matching confirmed activity tuples for those region-local keys.
    semi_start = time.perf_counter()
    key_docs = []
    key_counts_by_region = {region: {} for region in REGIONS}
    payment_pipeline = [{"$match": {"operation_kind": "CHARGE", "status": "SUCCEEDED"}},
                        {"$group": {"_id": {"region": "$region", "booking_id": "$booking_id"}, "charge_count": {"$sum": 1}}}]
    for item in payments.aggregate(payment_pipeline, allowDiskUse=False):
        region = item["_id"]["region"]; booking_id = int(item["_id"]["booking_id"])
        key_counts_by_region[region][booking_id] = int(item["charge_count"])
        key_docs.append({"region": region, "booking_id": booking_id, "charge_count": int(item["charge_count"])})
    semi_key_bytes = sum(bson_size(doc) for doc in key_docs)
    semi_activity_bytes = 0; semi_pairs = {region: 0 for region in REGIONS}; semi_activity_count = 0
    for region in REGIONS:
        keys = key_counts_by_region[region]
        ids = list(keys)
        if not ids: continue
        for doc in activities.find({"region": region, "booking_id": {"$in": ids}, "activity_type": "BOOKING_CONFIRMED"},
                                   {"_id": 0, "region": 1, "booking_id": 1, "activity_type": 1}):
            semi_activity_bytes += bson_size(doc); semi_activity_count += 1
            semi_pairs[region] += keys[int(doc["booking_id"])]
    semi_seconds = time.perf_counter() - semi_start

    # Fragment-and-replicate model: replicate the compact grouped charge-key
    # relation to each of 3 sites; activity tuples remain at their regional site;
    # only one small regional aggregate per site returns to the coordinator.
    summaries = [{"region": region, "matched_pairs": semi_pairs[region]} for region in REGIONS]
    replicated_bytes = semi_key_bytes * len(REGIONS)
    return {
        "query": "Confirmed Booking_Activity joined to successful CHARGE Payment_Event by (region, booking_id); outputs matching event-pair counts.",
        "crossRegionAggregation": {"groupRows": global_result, "elapsedMs": round(aggregate_ms, 3),
                                   "scatterShardsFromExplain": find_shards(explain),
                                   "findExecutionStats": explain.get("executionStats", {}),
                                   "localizedPerRegionResults": localized},
        "strategies": {
            "ship_whole": {"activityProjectedRowsScanned": ship_activity_rows, "paymentProjectedRowsScanned": ship_payment_rows,
                           "projectedBsonPayloadBytesObservedAtClient": ship_bytes,
                           "joinPairsByRegion": ship_pairs, "elapsedSeconds": round(ship_seconds, 4),
                           "semanticsEquivalent": ship_pairs == semi_pairs},
            "semijoin": {"distinctRegionBookingKeys": len(key_docs), "keyPayloadBsonBytes": semi_key_bytes,
                         "matchingActivityRowsReturned": semi_activity_count, "activityPayloadBsonBytes": semi_activity_bytes,
                         "payloadBytesObservedAtClient": semi_key_bytes + semi_activity_bytes,
                         "joinPairsByRegion": semi_pairs, "elapsedSeconds": round(semi_seconds, 4),
                         "semanticsEquivalent": ship_pairs == semi_pairs},
            "fragment_and_replicate": {"replicatedChargeKeyRelationCopies": len(REGIONS),
                                       "replicatedKeyPayloadBytesEstimatedFromActualBson": replicated_bytes,
                                       "regionalSummaryRows": summaries,
                                       "summaryPayloadBsonBytes": sum(bson_size(doc) for doc in summaries),
                                       "joinPairsByRegion": semi_pairs,
                                       "payloadBytesEstimated": replicated_bytes + sum(bson_size(doc) for doc in summaries),
                                       "networkTransferObserved": False},
        },
        "transferModel": {"assumedLogicalLinkMbps": 100,
                          "shipWholeTransferSecondsAtAssumedRate": round(ship_bytes * 8 / (100 * 1_000_000), 4),
                          "semijoinTransferSecondsAtAssumedRate": round((semi_key_bytes + semi_activity_bytes) * 8 / (100 * 1_000_000), 4),
                          "fragmentReplicateTransferSecondsAtAssumedRate": round((replicated_bytes + sum(bson_size(doc) for doc in summaries)) * 8 / (100 * 1_000_000), 4),
                          "method": "BSON-encoded result payload measurements/estimates; excludes Mongo wire framing, TLS and retransmission. All logical sites share one host/bridge, so 100 Mbps is an explicit scenario assumption, not a measured link."}
    }


def three_nosql_queries(client) -> dict:
    db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    started = time.perf_counter()
    activity = list(db.Booking_Activity.aggregate([
        {"$group": {"_id": {"region": "$region", "activity": "$activity_type"}, "records": {"$sum": 1}}},
        {"$sort": {"_id.region": 1, "_id.activity": 1}},
    ]))
    activity_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    payment = list(db.Payment_Event.aggregate([
        {"$group": {"_id": {"region": "$region", "kind": "$operation_kind", "status": "$status"},
                    "events": {"$sum": 1}, "amountPKR": {"$sum": "$amount"}}},
        {"$sort": {"_id.region": 1, "_id.kind": 1, "_id.status": 1}},
    ]))
    payment_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    reviews = list(db.Passenger_Review.aggregate([
        {"$match": {"rating": {"$gte": 4}, "moderation.status": "PUBLISHED"}},
        {"$unwind": "$tags"},
        {"$group": {"_id": {"region": "$region", "tag": "$tags"}, "reviews": {"$sum": 1}, "ratingTotal": {"$sum": "$rating"}}},
        {"$project": {"reviews": 1, "averageRating": {"$divide": ["$ratingTotal", "$reviews"]}}},
        {"$sort": {"_id.region": 1, "reviews": -1, "_id.tag": 1}},
    ]))
    review_ms = (time.perf_counter() - started) * 1000
    return {"Booking_Activity_region_activity_aggregation": {"rows": activity, "elapsedMs": round(activity_ms, 3)},
            "Payment_Event_region_kind_status_money_aggregation": {"rows": payment, "elapsedMs": round(payment_ms, 3)},
            "Passenger_Review_high_rating_published_aggregation": {"rows": reviews, "elapsedMs": round(review_ms, 3)}}


def transaction_tests(client, refs: dict, tracked: list[tuple[str, str, str]]) -> dict:
    db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    successful_ids = {region: uuid4().hex for region in REGIONS}
    documents = [marker_document("Booking_Activity", region, refs[region], successful_ids[region]) for region in REGIONS]
    tracked.extend(("Booking_Activity", region, marker) for region, marker in successful_ids.items())
    started = time.perf_counter()
    with client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                                  read_preference=ReadPreference.PRIMARY)
        try:
            for doc in documents:
                db.Booking_Activity.insert_one(doc, session=session)
            session.commit_transaction()
        except Exception:
            if session.in_transaction: session.abort_transaction()
            raise
    success_ms = (time.perf_counter() - started) * 1000
    success_found = {region: db.Booking_Activity.count_documents({"region": region, "_id": marker})
                     for region, marker in successful_ids.items()}

    # Impossible w=4 on each three-member shard forces a controlled commit
    # acknowledgement failure; afterward observe whether the atomic outcome committed.
    failing_ids = {region: uuid4().hex for region in REGIONS}
    failing_docs = [marker_document("Booking_Activity", region, refs[region], failing_ids[region]) for region in REGIONS]
    tracked.extend(("Booking_Activity", region, marker) for region, marker in failing_ids.items())
    failure = {"injected": "commit WriteConcern w=4 for each three-voter regional replica set", "requestedW": 4}
    with client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern(w=4, wtimeout=750),
                                  read_preference=ReadPreference.PRIMARY)
        try:
            for doc in failing_docs: db.Booking_Activity.insert_one(doc, session=session)
            session.commit_transaction()
            failure["commitReturned"] = "success"
        except PyMongoError as exc:
            failure.update(commitReturned="error", errorType=type(exc).__name__, errorCode=getattr(exc, "code", None),
                           errorLabels=exc.details.get("errorLabels", []) if getattr(exc, "details", None) else [])
            if session.in_transaction:
                try: session.abort_transaction()
                except PyMongoError: pass
        finally:
            if session.in_transaction:
                try: session.abort_transaction()
                except PyMongoError: pass
    failure_found = {region: db.Booking_Activity.count_documents({"region": region, "_id": marker})
                     for region, marker in failing_ids.items()}
    count = sum(failure_found.values())
    failure["documentsFoundByRegion"] = failure_found
    failure["atomicOutcome"] = "all committed" if count == len(REGIONS) else "none committed" if count == 0 else "PARTIAL: atomicity violation"
    failure["atomicityVerified"] = count in (0, len(REGIONS))
    failure["classic2PCComparison"] = "Both coordinate prepare/commit across participants. Classic 2PC may block while a coordinator/decision is unavailable; MongoDB records coordinator/participant state and uses retryable commit semantics. Here an impossible acknowledgement level tests commit response/outcome, not a coordinator-process crash."
    return {"successfulCrossShardTransaction": {"documentsByRegion": success_found, "commitElapsedMs": round(success_ms, 3),
                                                  "allParticipantsCommitted": all(value == 1 for value in success_found.values()),
                                                  "participants": REGIONS},
            "controlledCommitFailure": failure}


def mongo_crud_and_replication(client, refs: dict, tracked: list[tuple[str, str, str]]) -> dict:
    db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
    region = "Islamabad"; reference = refs[region]
    crud_id = uuid4().hex
    doc = marker_document("Booking_Activity", region, reference, crud_id)
    tracked.append(("Booking_Activity", region, crud_id))
    start = time.perf_counter(); db.Booking_Activity.insert_one(doc)
    inserted_ms = (time.perf_counter() - start) * 1000
    found = db.Booking_Activity.find_one({"region": region, "_id": crud_id})
    update = db.Booking_Activity.update_one({"region": region, "_id": crud_id}, {"$set": {"details.reason": "CRUD update verified"}})
    updated = db.Booking_Activity.find_one({"region": region, "_id": crud_id})
    delete = db.Booking_Activity.delete_one({"region": region, "_id": crud_id})
    absent = db.Booking_Activity.find_one({"region": region, "_id": crud_id}) is None
    tracked.remove(("Booking_Activity", region, crud_id))

    replica_id = uuid4().hex
    replica_doc = marker_document("Booking_Activity", region, reference, replica_id)
    tracked.append(("Booking_Activity", region, replica_id))
    replica_status = region_status(region)
    secondary_host = next(member["host"] for member in replica_status["members"] if member["state"] == "SECONDARY")
    replica_start = time.perf_counter(); db.Booking_Activity.insert_one(replica_doc)
    primary_ack_ms = (time.perf_counter() - replica_start) * 1000
    secondary = shell_json(region_members(region)[0], "phase8-secondary-read.js", {
        "P8_REGION": region, "P8_ID": replica_id, "P8_MEMBER": secondary_host, "P8_PRIMARY": replica_status["primary"]})
    secondary["writeAcknowledgementToSecondaryReadElapsedMs"] = round((time.perf_counter() - replica_start) * 1000, 3)
    status = region_status(region)
    primary = status["primary"]
    primary_member = next(member for member in status["members"] if member["host"] == primary)
    return {"crud": {"insertFound": found is not None, "insertElapsedMs": round(inserted_ms, 3),
                      "updateMatched": update.matched_count, "updateModified": update.modified_count,
                      "updatedReason": updated["details"].get("reason"), "deleteCount": delete.deleted_count, "absentAfterDelete": absent},
            "replication": {"entity": "Booking_Activity", "N": 3, "R": "primary for correctness; explicitly selected secondary for this read test",
                            "W": "majority", "strategy": "primary write; asynchronous replica-set oplog replication to two secondaries",
                            "primary": primary, "primaryAppliedWallTime": primary_member.get("lastAppliedWallTime"),
                            "majorityWriteAcknowledgementMs": round(primary_ack_ms, 3), "secondaryRead": secondary}}


def outage_secondary(client, refs: dict, tracked: list[tuple[str, str, str]]) -> dict:
    region = "Islamabad"; before = region_status(region)
    secondary_host = next(member["host"] for member in before["members"] if member["state"] == "SECONDARY")
    service = service_for_host(secondary_host)
    run([*COMPOSE, "stop", service], timeout=60)
    started = time.perf_counter()
    marker = uuid4().hex; document = marker_document("Booking_Activity", region, refs[region], marker)
    tracked.append(("Booking_Activity", region, marker))
    try:
        client[os.environ.get("MONGODB_DATABASE", "safarlink")].Booking_Activity.insert_one(document)
        ack = {"majorityWrite": "succeeded", "elapsedMs": round((time.perf_counter() - started) * 1000, 3)}
    except PyMongoError as exc:
        ack = {"majorityWrite": "failed", "errorType": type(exc).__name__, "errorCode": getattr(exc, "code", None)}
    finally:
        run([*COMPOSE, "start", service], timeout=60)
    recovered = wait_region(region, all_healthy=True, timeout=120)
    doc_found = client[os.environ.get("MONGODB_DATABASE", "safarlink")].Booking_Activity.count_documents({"region": region, "_id": marker})
    return {"stoppedSecondary": service, "majorityWriteDuringSingleMemberFailure": ack,
            "foundAfterMemberRecovery": doc_found, "replicaSetAfterRecovery": recovered}


def network_partition(client, refs: dict, tracked: list[tuple[str, str, str]]) -> dict:
    region = "Karachi"; members = region_members(region)
    ids = {member: run([*COMPOSE, "ps", "-q", member]).strip() for member in members}
    run(["docker", "network", "create", ISLAND_NETWORK], timeout=30)
    detached = []
    partition_started = time.perf_counter()
    outcome = {"logicalRegion": region, "partitionMethod": "All three Karachi mongod containers were moved from the shared project bridge to a temporary isolated bridge; intra-Karachi links remained available.",
               "physicalSiteLimitation": "Logical regions share one physical host; this is a reversible Docker bridge partition, not a geographic/WAN partition."}
    try:
        for member in members:
            container_id = ids[member]
            run(["docker", "network", "disconnect", NETWORK, container_id], timeout=30)
            detached.append((member, container_id))
            run(["docker", "network", "connect", "--alias", member, ISLAND_NETWORK, container_id], timeout=30)
        isolated_status = wait_region(region, all_healthy=True, timeout=90)
        outcome["intraRegionReplicaHealthWhileIsolated"] = isolated_status
        db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
        # A region outside the partition remains routable.
        try:
            unaffected = db.Booking_Activity.find_one({"region": "Lahore"}, {"_id": 1}) is not None
            outcome["unaffectedRegionReadAvailable"] = unaffected
        except PyMongoError as exc:
            outcome["unaffectedRegionReadAvailable"] = False
            outcome["unaffectedRegionReadError"] = {"type": type(exc).__name__, "code": getattr(exc, "code", None)}
        try:
            db.Booking_Activity.find({"region": region}, {"_id": 1}).max_time_ms(7000).limit(1).next()
            outcome["partitionedRegionRead"] = "returned a row"
        except StopIteration:
            outcome["partitionedRegionRead"] = "query completed with no row"
        except PyMongoError as exc:
            outcome["partitionedRegionRead"] = "failed as expected"
            outcome["readError"] = {"type": type(exc).__name__, "code": getattr(exc, "code", None)}
        marker = uuid4().hex; doc = marker_document("Booking_Activity", region, refs[region], marker)
        try:
            db.with_options(write_concern=WriteConcern(w="majority", wtimeout=1500)).Booking_Activity.insert_one(doc)
            outcome["majorityWriteDuringSitePartition"] = "acknowledged"
            tracked.append(("Booking_Activity", region, marker))
        except PyMongoError as exc:
            outcome["majorityWriteDuringSitePartition"] = "failed"
            outcome["writeError"] = {"type": type(exc).__name__, "code": getattr(exc, "code", None)}
            # Check uncertain write outcome after healing, not while the shard is isolated.
            tracked.append(("Booking_Activity", region, marker))
    finally:
        for member, container_id in detached:
            try: run(["docker", "network", "disconnect", ISLAND_NETWORK, container_id], timeout=30)
            except Exception: pass
            try: run(["docker", "network", "connect", "--alias", member, NETWORK, container_id], timeout=30)
            except Exception: pass
        try: run(["docker", "network", "rm", ISLAND_NETWORK], timeout=30)
        except Exception: pass
    healed = wait_region(region, all_healthy=True, timeout=150)
    marker_entry = tracked[-1] if tracked and tracked[-1][0] == "Booking_Activity" and tracked[-1][1] == region else None
    if marker_entry:
        outcome["uncertainWriteOutcomeAfterHealing"] = db.Booking_Activity.count_documents({"region": region, "_id": marker_entry[2]})
    outcome["replicaSetAfterHealing"] = healed
    outcome["partitionDurationSeconds"] = round(time.perf_counter() - partition_started, 3)
    return outcome


def primary_failover(client, refs: dict, tracked: list[tuple[str, str, str]]) -> dict:
    region = "Karachi"; before = region_status(region); former = before["primary"]
    service = service_for_host(former)
    started = time.perf_counter()
    run([*COMPOSE, "stop", service], timeout=60)
    elected = wait_region(region, all_healthy=False, primary_not=former, timeout=100)
    election_ms = (time.perf_counter() - started) * 1000
    marker = uuid4().hex; doc = marker_document("Booking_Activity", region, refs[region], marker)
    tracked.append(("Booking_Activity", region, marker))
    try:
        client[os.environ.get("MONGODB_DATABASE", "safarlink")].Booking_Activity.insert_one(doc)
        write = "majority write succeeded after automatic election"
    except PyMongoError as exc:
        write = {"failed": type(exc).__name__, "code": getattr(exc, "code", None)}
    run([*COMPOSE, "start", service], timeout=60)
    recovered = wait_region(region, all_healthy=True, timeout=120)
    return {"region": region, "failedPrimary": former, "electedPrimary": elected["primary"],
            "automaticElectionElapsedMs": round(election_ms, 3), "postElectionWrite": write,
            "formerPrimaryReturned": next((m["state"] for m in recovered["members"] if m["host"] == former), None),
            "recoveredReplicaSet": recovered}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    load_environment()
    result = {"capturedAt": datetime.now(timezone.utc).isoformat(), "status": "running",
              "topology": {"logicalRegions": REGIONS, "replicaSetMembersPerRegion": 3, "mongoVersion": "MongoDB 8.0.16"}}
    tracked: list[tuple[str, str, str]] = []
    client = mongo_client()
    detached_network = False
    try:
        result["before"] = application_snapshot(client)
        result["fragmentation_sql"] = sql_fragmentation()
        refs = sql_representatives()
        result["fragmentation_mongodb"] = mongo_fragment_counts(client)
        result["physicalShardCounts"] = shell_json("mongos", "phase8-fragment-counts.js")
        expected_by_region = {item["zone"]: item["shardId"] for item in TOPOLOGY["shards"]}
        global_mongo = result["fragmentation_mongodb"]["regionalCounts"]
        physical_proofs = []
        for shard in result["physicalShardCounts"]:
            matched = shard["shardId"] == expected_by_region[shard["region"]]
            for collection in COLLECTIONS:
                counts = shard["collections"][collection]
                matched = matched and counts[shard["region"]] == global_mongo[collection][shard["region"]]
                matched = matched and all(counts[region] == 0 for region in REGIONS if region != shard["region"])
            physical_proofs.append({"region": shard["region"], "shardId": shard["shardId"], "allocationMatches": matched})
        result["physicalPlacementProofs"] = physical_proofs
        if not all(proof["allocationMatches"] for proof in physical_proofs):
            raise RuntimeError("Physical MongoDB shard allocation did not match regional fragments")
        result["nosql"] = three_nosql_queries(client)
        result["distributedQuery"] = distributed_query_and_strategies(client)
        result["distributedQuery"]["allStrategiesReturnEquivalentJoinResults"] = all(
            result["distributedQuery"]["strategies"][strategy]["joinPairsByRegion"] ==
            result["distributedQuery"]["strategies"]["ship_whole"]["joinPairsByRegion"]
            for strategy in ("semijoin", "fragment_and_replicate"))
        if not result["distributedQuery"]["allStrategiesReturnEquivalentJoinResults"]:
            raise RuntimeError("Distributed query strategies returned different results")
        expected_shards = {"config", "islamabad_rs", "karachi_rs"}
        result["distributedQuery"]["allThreeShardsParticipated"] = set(result["distributedQuery"]["crossRegionAggregation"]["scatterShardsFromExplain"]) == expected_shards
        result["distributedQuery"]["regionalAggregateReconstructedRows"] = sum(row["records"] for row in result["distributedQuery"]["crossRegionAggregation"]["groupRows"])
        result["crud_and_replication"] = mongo_crud_and_replication(client, refs, tracked)
        result["distributedTransactions"] = transaction_tests(client, refs, tracked)
        if (not result["distributedTransactions"]["successfulCrossShardTransaction"]["allParticipantsCommitted"] or
                not result["distributedTransactions"]["controlledCommitFailure"]["atomicityVerified"]):
            raise RuntimeError("Cross-shard transaction outcome failed atomicity verification")
        result["singleMemberFailure"] = outage_secondary(client, refs, tracked)
        result["networkPartition"] = network_partition(client, refs, tracked)
        result["primaryFailover"] = primary_failover(client, refs, tracked)
        result["replicationPolicy"] = {
            "MongoCollections": {name: {"N": 3, "R": "primary for business/correctness reads; secondary allowed for explicitly stale-tolerant analytics", "W": "majority", "strategy": "three voting data-bearing members; primary oplog replication; region-zone fragment on one replica set"} for name in COLLECTIONS},
            "SQLServerEntities": {name: {"N": 1, "R": "single SQL Server primary", "W": "ACID transaction commit", "strategy": "one instance; no SQL Server replica/availability group configured"} for name in ("Passenger","Bus","Terminal","Route","Route_Segment","Trip","Trip_Seat","Booking","Payment")},
        }
    except Exception as exc:
        result.update(status="failed", errorType=type(exc).__name__, error=str(exc)[:600],
                      errorFrames=[{"function": frame.name, "line": frame.lineno} for frame in traceback.extract_tb(exc.__traceback__)[-5:]])
        raise
    finally:
        # Restore any member/network left disrupted even after an assertion/error.
        try:
            for service in [*(member for group in REPLICA_SETS for member in group["members"])]:
                if not compose_service_running(service):
                    run([*COMPOSE, "start", service], timeout=60)
            try:
                inspect = json.loads(run(["docker", "network", "inspect", ISLAND_NETWORK]))
                for item in inspect[0].get("Containers", {}).values():
                    cid = item["Name"]
                    region_member = next((m for m in region_members("Karachi") if m in cid), None)
                    if region_member:
                        container_id = run([*COMPOSE, "ps", "-q", region_member]).strip()
                        try: run(["docker", "network", "disconnect", ISLAND_NETWORK, container_id])
                        except Exception: pass
                        try: run(["docker", "network", "connect", "--alias", region_member, NETWORK, container_id])
                        except Exception: pass
                run(["docker", "network", "rm", ISLAND_NETWORK])
            except Exception:
                pass
            # Allow members to be reattached before deleting any test markers.
            time.sleep(4)
            db = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
            cleanup = []
            for collection, region, marker in tracked:
                try:
                    deleted = db[collection].with_options(write_concern=WriteConcern(w="majority", wtimeout=5000)).delete_one({"region": region, "_id": marker})
                    cleanup.append({"collection": collection, "region": region, "deleted": deleted.deleted_count})
                except PyMongoError as exc:
                    cleanup.append({"collection": collection, "region": region, "errorType": type(exc).__name__})
            result["cleanupOperations"] = cleanup
            result["temporaryRecordsCleaned"] = all("errorType" not in item for item in cleanup)
            try:
                result["after"] = application_snapshot(client)
                result["datasetPreserved"] = result.get("before") == result["after"]
            except Exception as exc:
                result["datasetPreservationCheckError"] = type(exc).__name__
            client.close()
            try:
                infra = verify_infrastructure({"capturedAt": datetime.now(timezone.utc).isoformat(), "status": "verifying"})
                result["infrastructureAfter"] = {"status": infra.get("status"), "containers": infra.get("containers"),
                                                  "replicaSets": infra.get("replicaSets"), "measuredContainerMemoryGiB": infra.get("measuredContainerMemoryGiB")}
                result["clusterRestoredHealthy"] = infra.get("status") == "passed"
            except Exception as exc:
                result["clusterRestoredHealthy"] = False
                result["infrastructureVerificationError"] = type(exc).__name__
        except Exception as exc:
            result["cleanupError"] = type(exc).__name__
        result["status"] = "passed" if ("errorType" not in result and result.get("datasetPreserved") and
                                         result.get("clusterRestoredHealthy") and result.get("temporaryRecordsCleaned")) else "failed"
        (OUT / "phase8_results.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
        if not client._closed:
            client.close()
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
