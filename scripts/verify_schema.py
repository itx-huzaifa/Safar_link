"""Capture real schema metadata and run opt-in live tests with temporary fixtures."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from bson import json_util

from backend.app.database import load_environment, mongo_client, sqlserver_connection
from scripts.infra_common import ROOT, TOPOLOGY
from scripts.initialize_schema import application_database

TABLES = ["Passenger","Bus","Terminal","Route","Route_Segment","Trip","Trip_Seat","Booking","Payment"]


def metadata() -> dict:
    result = {"sqlDatabase": application_database()}
    with sqlserver_connection(database=application_database()) as connection:
        with connection.cursor(as_dict=True) as cursor:
            cursor.execute("""SELECT t.name AS table_name,c.name AS column_name,TYPE_NAME(c.system_type_id) AS data_type,
                c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity
                FROM sys.tables t JOIN sys.columns c ON t.object_id=c.object_id
                WHERE t.schema_id=SCHEMA_ID('dbo') ORDER BY t.name,c.column_id""")
            result["columns"] = list(cursor.fetchall())
            cursor.execute("""SELECT OBJECT_NAME(f.parent_object_id) AS child_table,f.name,
                OBJECT_NAME(f.referenced_object_id) AS parent_table,f.is_disabled,f.is_not_trusted
                FROM sys.foreign_keys f ORDER BY f.name""")
            result["foreignKeys"] = list(cursor.fetchall())
            cursor.execute("SELECT name,definition,is_disabled,is_not_trusted FROM sys.check_constraints ORDER BY name")
            result["checks"] = list(cursor.fetchall())
            cursor.execute("""SELECT OBJECT_NAME(i.object_id) AS table_name,i.name,i.is_primary_key,i.is_unique,i.filter_definition
                FROM sys.indexes i JOIN sys.tables t ON t.object_id=i.object_id
                WHERE i.index_id>0 AND t.schema_id=SCHEMA_ID('dbo') ORDER BY t.name,i.name""")
            result["indexes"] = list(cursor.fetchall())
            cursor.execute("SELECT OBJECT_NAME(parent_object_id) AS table_name,name,definition FROM sys.default_constraints ORDER BY name")
            result["defaults"] = list(cursor.fetchall())
            cursor.execute("SELECT name,type_desc FROM sys.objects WHERE is_ms_shipped=0 AND type IN ('P','V','FN','IF','TF','TR')")
            result["deferredProgrammingObjects"] = list(cursor.fetchall())
            result["sqlRowCounts"] = {}
            for table in TABLES:
                cursor.execute(f"SELECT COUNT_BIG(*) AS count FROM dbo.[{table}]")
                result["sqlRowCounts"][table] = cursor.fetchone()["count"]
    load_environment()
    with mongo_client() as client:
        database = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
        result["mongoDatabase"] = database.name
        result["collections"] = {}
        for name in TOPOLOGY["collections"]:
            info = list(database.list_collections(filter={"name": name}))[0]
            shard = client.config.collections.find_one({"_id": database.name + "." + name})
            result["collections"][name] = {
                "options": info["options"], "indexes": list(database[name].list_indexes()),
                "shardKey": shard["key"], "uniqueShardKey": shard.get("unique", False),
                "zones": list(client.config.tags.find({"ns": database.name + "." + name}, {"_id":0})),
                "documentCount": database[name].count_documents({}),
            }
        result["registeredShards"] = client.admin.command("listShards")["shards"]
        result["legacyReservedNamespaces"] = sorted({item["ns"] for item in client.config.tags.find({"ns":{"$nin":[database.name+"."+name for name in TOPOLOGY["collections"]]}})})
    return json.loads(json_util.dumps(result))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT/"evidence/phase3_verification.json")
    options = parser.parse_args()
    result = {"capturedAt": datetime.now(timezone.utc).isoformat(), "status": "verifying"}
    try:
        result["before"] = metadata()
        environment = {**os.environ, "SAFARLINK_INTEGRATION": "1"}
        command = [sys.executable, "-m", "pytest", "-q", "--tb=short", "--junitxml=evidence/phase3_tests.xml", "tests"]
        checked = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, text=True, timeout=240)
        def sanitize(output):
            for name in ("SQLSERVER_PASSWORD", "MONGO_ROOT_PASSWORD", "MONGO_CLUSTER_KEY"):
                value = os.environ.get(name)
                if value:
                    output = output.replace(value, "[REDACTED]")
            return output
        result["tests"] = {"command": "SAFARLINK_INTEGRATION=1 python -m pytest -q --tb=short --junitxml=evidence/phase3_tests.xml tests",
                           "exitCode": checked.returncode, "stdout": sanitize(checked.stdout), "stderr": sanitize(checked.stderr)}
        result["after"] = metadata()
        result["temporaryRecordsCleaned"] = (
            result["before"]["sqlRowCounts"] == result["after"]["sqlRowCounts"] and
            {name: info["documentCount"] for name,info in result["before"]["collections"].items()} ==
            {name: info["documentCount"] for name,info in result["after"]["collections"].items()})
        result["status"] = "passed" if checked.returncode == 0 and result["temporaryRecordsCleaned"] else "failed"
        result["scope"] = "Real constraints, two-connection contention, JSON validation and routed temporary documents; no dataset or benchmark"
    except Exception as error:
        result.update(status="failed", errorType=type(error).__name__,
                      message="Verification did not complete; raw driver errors withheld to protect credentials")
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(result, indent=2)+"\n")
    print(json.dumps({key:result[key] for key in ("status","tests","temporaryRecordsCleaned") if key in result}, indent=2))
    raise SystemExit(0 if result["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
