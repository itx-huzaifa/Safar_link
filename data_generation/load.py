"""Load verified artifacts in batches; never truncate, overwrite, or delete records."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from bson import json_util

from backend.app.database import mongo_client, sqlserver_connection
from data_generation.common import (COLLECTIONS, COUNTS, DEFAULT_OUTPUT, IDENTITY, PROPERTY, TABLES,
                                    batches, checked_manifest, line, read_sql, save_json)
from scripts.initialize_schema import application_database


def sql_fingerprint(cursor, table):
    columns = TABLES[table]
    order = columns[:2] if table in {"Route_Segment", "Trip_Seat"} else columns[:1]
    cursor.execute(f"SELECT {','.join(columns)} FROM dbo.[{table}] ORDER BY {','.join(order)}")
    result, count = hashlib.sha256(), 0
    while rows := cursor.fetchmany(1000):
        for row in rows:
            values = list(row)
            if table == "Booking":
                values[1] = str(values[1]).lower()
            result.update(line(values).encode("utf-8"))
            count += 1
    return {"count": count, "sha256": result.hexdigest()}


def versions(cursor, table):
    key = "booking_id" if table == "Booking" else "payment_id"
    cursor.execute(f"SELECT {key}, row_version FROM dbo.[{table}]")
    return {key: bytes(value).hex() for key, value in cursor.fetchall()}


def documents(path, collection, booking_versions, payment_versions):
    with path.open(encoding="utf-8") as stream:
        for raw in stream:
            document = json_util.loads(raw)
            if collection == "Booking_Activity":
                document["source_version"] = booking_versions[document["booking_id"]]
            elif collection == "Payment_Event":
                document["source_version"] = payment_versions[document["payment_id"]]
            yield document


def read_marker(cursor):
    cursor.execute("SELECT CAST(value AS nvarchar(4000)) FROM sys.extended_properties WHERE class=0 AND name=%s", (PROPERTY,))
    row = cursor.fetchone()
    return json.loads(row[0]) if row else None


def save_marker(cursor, marker, exists=True):
    # A database extended property records ownership without a tenth data table.
    procedure = "sp_updateextendedproperty" if exists else "sp_addextendedproperty"
    cursor.execute(f"EXEC sys.{procedure} @name=%s, @value=%s", (PROPERTY, json.dumps(marker, separators=(",", ":"))))


def load(directory: Path, evidence: Path) -> dict:
    manifest = checked_manifest(directory)
    signature = hashlib.sha256(json.dumps(manifest["sha256"], sort_keys=True).encode()).hexdigest()
    began = time.perf_counter()
    result = {"captured_at": datetime.now(timezone.utc).isoformat(), "group_number": manifest["group_number"],
              "artifact_fingerprint": signature, "sql": {}, "mongo": {}, "status": "loading"}
    with sqlserver_connection(database=application_database(), timeout=120) as connection, mongo_client() as client:
        database = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
        cursor = connection.cursor()
        cursor.execute("DECLARE @r int; EXEC @r=sys.sp_getapplock @Resource='SafarLink_Phase4', @LockMode='Exclusive', @LockOwner='Session', @LockTimeout=0; SELECT @r")
        if cursor.fetchone()[0] < 0:
            raise RuntimeError("Another Phase 4 loader owns the session lock")
        marker = read_marker(cursor)
        if marker is None:
            for table in TABLES:
                cursor.execute(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")
                if cursor.fetchone()[0]:
                    raise ValueError(f"Refusing unowned nonempty SQL table: {table}")
            for name in COLLECTIONS:
                if database[name].find_one({}, {"_id": 1}):
                    raise ValueError(f"Refusing unowned nonempty MongoDB collection: {name}")
            marker = {"group_number": manifest["group_number"], "fingerprint": signature, "tables": [], "complete": False}
            save_marker(cursor, marker, exists=False)
            connection.commit()
        if marker["group_number"] != manifest["group_number"] or marker["fingerprint"] != signature:
            raise ValueError("Database belongs to a different dataset; no records changed")
        for table, columns in TABLES.items():
            started = time.perf_counter()
            actual = sql_fingerprint(cursor, table)
            if table in marker["tables"]:
                if actual != {"count": COUNTS[table], "sha256": manifest["sha256"][table + ".jsonl"]}:
                    raise ValueError(f"Existing SQL data drift in {table}; refusing to overwrite")
                result["sql"][table] = {"mode": "verified_existing", "count": actual["count"], "seconds": time.perf_counter() - started}
                connection.commit()
                continue
            if actual["count"]:
                raise ValueError(f"Unexpected records in incomplete table {table}")
            try:
                cursor.execute("SET XACT_ABORT ON; SET NOCOUNT ON")
                if table in IDENTITY:
                    cursor.execute(f"SET IDENTITY_INSERT dbo.[{table}] ON")
                # One multi-row INSERT per <=500 records, with keys/constraints
                # enabled. No per-record network round trips or bulk FK bypass.
                for batch in batches(read_sql(directory / (table + ".jsonl"), table), 500):
                    placeholders = "(" + ",".join(["%s"] * len(columns)) + ")"
                    statement = f"INSERT INTO dbo.[{table}] ({','.join(columns)}) VALUES " + ",".join([placeholders] * len(batch))
                    cursor.execute(statement, tuple(value for row in batch for value in row))
                if table in IDENTITY:
                    cursor.execute(f"SET IDENTITY_INSERT dbo.[{table}] OFF")
                loaded = sql_fingerprint(cursor, table)
                if loaded != {"count": COUNTS[table], "sha256": manifest["sha256"][table + ".jsonl"]}:
                    raise ValueError(f"Inserted SQL content mismatch in {table}")
                marker["tables"].append(table)
                save_marker(cursor, marker)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            result["sql"][table] = {"mode": "inserted", "count": loaded["count"], "seconds": time.perf_counter() - started}
            print(f"Loaded {table}: {loaded['count']}", flush=True)
            save_json(evidence, result)
        booking_versions, payment_versions = versions(cursor, "Booking"), versions(cursor, "Payment")
        connection.commit()
        for name in COLLECTIONS:
            started = time.perf_counter()
            collection = database[name]
            # Compare the complete existing key set before inserting anything.
            # Restart after interruption: compare existing content; insert missing
            # documents only. Never upsert/replace another observation.
            expected_keys = {(doc["region"], doc["_id"]) for doc in documents(directory / (name + ".jsonl"), name, booking_versions, payment_versions)}
            existing_keys = {(doc["region"], doc["_id"]) for doc in collection.find({}, {"region": 1, "_id": 1})}
            if not existing_keys <= expected_keys:
                raise ValueError(f"Unexpected MongoDB records in {name}; no deletion or overwrite allowed")
            inserted, matched = 0, 0
            for batch in batches(documents(directory / (name + ".jsonl"), name, booking_versions, payment_versions)):
                wanted = [doc for doc in batch if (doc["region"], doc["_id"]) in existing_keys]
                if wanted:
                    query = {"$or": [{"region": region, "_id": {"$in": [doc["_id"] for doc in wanted if doc["region"] == region]}}
                                     for region in {doc["region"] for doc in wanted}]}
                    actual = {(doc["region"], doc["_id"]): doc for doc in collection.find(query)}
                    if any(actual.get((doc["region"], doc["_id"])) != doc for doc in wanted):
                        raise ValueError(f"Existing MongoDB document drift in {name}")
                    matched += len(wanted)
                missing = [doc for doc in batch if (doc["region"], doc["_id"]) not in existing_keys]
                if missing:
                    collection.insert_many(missing, ordered=True)
                    inserted += len(missing)
            count = collection.count_documents({})
            if count != COUNTS[name]:
                raise ValueError(f"Unexpected final count in {name}")
            result["mongo"][name] = {"inserted": inserted, "verified_existing": matched, "count": count,
                                      "seconds": time.perf_counter() - started}
            print(f"Loaded {name}: {count} ({inserted} new)", flush=True)
            save_json(evidence, result)
        marker["complete"] = True
        save_marker(cursor, marker)
        connection.commit()
    result.update(status="passed", load_seconds=time.perf_counter() - began,
                  generation_seconds=manifest["generation_seconds"], artifact_bytes=manifest["artifact_bytes"],
                  method="SQL multi-row INSERT <=500 rows, one transaction per table; Mongo insert_many <=1000 majority writes; timings include parsing, hashes and resume checks")
    save_json(evidence, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--evidence", type=Path, default=Path("evidence/phase4_load.json"))
    args = parser.parse_args()
    try:
        result = load(args.input, args.evidence)
    except Exception as error:
        # Driver messages can contain SQL literals; retain only the error type.
        result = {"status": "failed", "error_type": type(error).__name__,
                  "message": "Loading stopped. Preserve artifacts and inspect state privately; retry the identical artifacts to resume. No records were deleted."}
        save_json(args.evidence.with_name(args.evidence.stem + "_failure.json"), result)
        print(json.dumps(result, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
