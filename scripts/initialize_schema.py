"""Non-destructive initialization of the nine SQL tables and three zoned collections."""

import json
import os
import re

from bson import MinKey, MaxKey
from pymongo import ASCENDING

from backend.app.database import load_environment, mongo_client, sqlserver_connection
from scripts.infra_common import ROOT, TOPOLOGY


def application_database() -> str:
    load_environment()
    name = os.environ.get("SQLSERVER_APP_DATABASE", "safarlink")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", name) or name.lower() in {"master", "model", "msdb", "tempdb"}:
        raise ValueError("SQLSERVER_APP_DATABASE must be a safe, non-system database identifier")
    return name


def initialize_sql() -> dict:
    name = application_database()
    with sqlserver_connection(database="master", autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT DB_ID(%s)", (name,))
            if cursor.fetchone()[0] is None:
                cursor.execute(f"CREATE DATABASE [{name}]")
    batches = re.split(r"(?im)^\s*GO\s*$", (ROOT / "sqlserver/schema.sql").read_text())
    with sqlserver_connection(database=name) as connection:
        try:
            with connection.cursor() as cursor:
                for batch in batches:
                    if batch.strip():
                        cursor.execute(batch)
                cursor.execute("SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('dbo') ORDER BY name")
                tables = [row[0] for row in cursor.fetchall()]
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {"database": name, "tables": tables, "mode": "create missing objects only; no drop/truncate/reset"}


def initialize_mongo() -> dict:
    load_environment()
    name = os.environ.get("MONGODB_DATABASE", "safarlink")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,62}", name) or name in {"admin", "config", "local"}:
        raise ValueError("MONGODB_DATABASE must identify an application database")
    validators = json.loads((ROOT / "mongodb/validators.json").read_text())
    if set(validators) != set(TOPOLOGY["collections"]):
        raise ValueError("Validator names do not match the approved collection names")
    with mongo_client() as client:
        database = client[name]
        for collection_name, validator in validators.items():
            options = list(database.list_collections(filter={"name": collection_name}))
            if not options:
                database.create_collection(collection_name, validator=validator,
                                           validationLevel="strict", validationAction="error")
            else:
                actual = options[0]["options"]
                if actual.get("validator") != validator or actual.get("validationLevel", "strict") != "strict" or actual.get("validationAction", "error") != "error":
                    raise RuntimeError(f"Validator drift in {collection_name}; use a reviewed migration")
            namespace = name + "." + collection_name
            for shard in TOPOLOGY["shards"]:
                client.admin.command({"addShardToZone": shard["shardId"], "zone": shard["zone"]})
                client.admin.command({"updateZoneKeyRange": namespace,
                                      "min": {"region": shard["zone"], "_id": MinKey()},
                                      "max": {"region": shard["zone"], "_id": MaxKey()},
                                      "zone": shard["zone"]})
            database[collection_name].create_index([("region", ASCENDING), ("_id", ASCENDING)],
                                                    name="uq_region_id", unique=True)
            metadata = client.config.collections.find_one({"_id": namespace, "dropped": {"$ne": True}})
            if metadata and "key" in metadata:
                if list(metadata["key"].items()) != [("region", 1), ("_id", 1)] or metadata.get("unique") is not True:
                    raise RuntimeError(f"Shard-key drift in {collection_name}; use a reviewed migration")
            else:
                client.admin.command({"shardCollection": namespace, "key": {"region": 1, "_id": 1}, "unique": True})
        return {"database": name, "collections": list(validators), "shardKey": {"region": 1, "_id": 1},
                "zones": {shard["zone"]: shard["shardId"] for shard in TOPOLOGY["shards"]},
                "legacyNamespacePolicy": "Earlier metadata and unrelated collections are left unchanged"}


def main() -> None:
    stage = "sqlserver"
    result = {}
    try:
        result[stage] = initialize_sql()
        stage = "mongodb"
        result[stage] = initialize_mongo()
        result["status"] = "passed"
    except Exception as error:
        result.update(status="failed", stage=stage, errorType=type(error).__name__,
                      message="Initialization failed; no objects are dropped. Review metadata privately before retrying.")
        print(json.dumps(result, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
