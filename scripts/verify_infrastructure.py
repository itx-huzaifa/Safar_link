"""Read-only verification; output contains topology and metrics, no credentials."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from backend.app.database import mongo_client, sqlserver_connection
from scripts.infra_common import COMPOSE, REPLICA_SETS, mongo_script, run
from scripts.start_infrastructure import memory_bytes


def verify(result: dict) -> dict:
    result["stage"] = "sqlserver_connectivity"
    with sqlserver_connection(database="master") as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT CAST(SERVERPROPERTY('ProductVersion') AS varchar(50)), DB_NAME(), 1")
            version, database, one = cursor.fetchone()
            if one != 1:
                raise RuntimeError("SQL Server SELECT 1 failed")
            cursor.execute("SELECT name FROM sys.databases WHERE database_id > 4")
            application_databases = [row[0] for row in cursor.fetchall()]
            result["sqlserver"] = {"connected": True, "version": version, "database": database,
                                   "selectOne": one, "applicationDatabases": application_databases}
    result["stage"] = "mongos_connectivity"
    with mongo_client() as client:
        ping = client.admin.command("ping")
        hello = client.admin.command("hello")
        if ping["ok"] != 1 or hello.get("msg") != "isdbgrid":
            raise RuntimeError("MongoDB connection must reach mongos")
        result["mongoConnection"] = {"ping": ping["ok"], "router": hello["msg"],
                                      "version": client.server_info()["version"],
                                      "clientWriteConcern": client.write_concern.document}
    result["stage"] = "config_shard_and_zones"
    result["cluster"] = mongo_script("mongos", "verify-cluster.js")
    result["stage"] = "replica_health_and_lag"
    result["replicaSets"] = [mongo_script(replica_set["members"][0], "verify-replica.js", replica_set["name"])
                             for replica_set in REPLICA_SETS]
    result["stage"] = "containers_and_resources"
    raw = run([*COMPOSE, "ps", "--format", "json"])
    try:
        containers = json.loads(raw)
        if isinstance(containers, dict):
            containers = [containers]
    except json.JSONDecodeError:
        containers = [json.loads(line) for line in raw.splitlines() if line]
    result["containers"] = [{key: item.get(key) for key in ("Service", "State", "Health", "Publishers")}
                             for item in containers]
    expected_services = {"sqlserver", "mongos", *(member for replica in REPLICA_SETS for member in replica["members"])}
    if {item["Service"] for item in containers} != expected_services or any(item.get("Health") != "healthy" or item.get("State") != "running" for item in containers):
        raise RuntimeError("Expected eleven running, healthy project containers")
    identifiers = run([*COMPOSE, "ps", "-q"]).splitlines()
    # Docker inspect contains credentials. Retain only these safe runtime fields.
    inspected = json.loads(run(["docker", "inspect", *identifiers]))
    result["runtime"] = [{
        "service": item["Config"]["Labels"]["com.docker.compose.service"],
        "image": item["Config"]["Image"], "imageId": item["Image"],
        "memoryLimitBytes": item["HostConfig"]["Memory"],
        "restartCount": item["RestartCount"], "oomKilled": item["State"]["OOMKilled"],
        "persistentMounts": [{"volume": mount["Name"], "destination": mount["Destination"]}
                             for mount in item["Mounts"] if mount["Type"] == "volume"],
    } for item in inspected]
    for item in result["runtime"]:
        expected_image = ("mcr.microsoft.com/mssql/server:2022-CU22-ubuntu-22.04" if item["service"] == "sqlserver" else "mongo:8.0.16")
        expected_mounts = 0 if item["service"] == "mongos" else 1
        if item["image"] != expected_image or len(item["persistentMounts"]) != expected_mounts:
            raise RuntimeError("Unexpected image or persistent storage layout")
    stats = run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *identifiers], timeout=45)
    result["dockerStatsSnapshot"] = [json.loads(line) for line in stats.splitlines() if line]
    result["measuredContainerMemoryGiB"] = round(sum(memory_bytes(item["MemUsage"].split("/")[0])
                                                        for item in result["dockerStatsSnapshot"]) / 1024 ** 3, 3)
    result["memoryMeasurementMethod"] = "docker stats --no-stream snapshot; excludes reclaimable cache on Linux; not a peak measurement"
    result["deploymentLimits"] = {"logicalRegionsOnOnePhysicalHost": True,
                                  "singlePointsOfFailure": ["physical host", "SQL Server", "mongos"],
                                  "coupledRoles": "Lahore application data and cluster metadata share one replica set"}
    result["limits"] = {
        "crossShardDataQueriesAndTransactions": "Supported by topology; data-level checks belong to schema/transaction verification",
        "failoverAndNetworkPartitions": "Not exercised by this read-only verification",
        "lag": "Sequential direct applied-time samples against a primary reference, plus coarse heartbeat offsets; not a workload latency benchmark",
    }
    result["status"] = "passed"
    result["stage"] = "complete"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write a fresh JSON evidence file")
    options = parser.parse_args()
    result = {"capturedAt": datetime.now(timezone.utc).isoformat(), "status": "verifying"}
    try:
        result = verify(result)
        passed = True
    except Exception as error:
        result.update(status="failed", errorType=type(error).__name__,
                      message="Verification did not complete at the recorded stage. Raw errors are withheld to protect credentials.")
        passed = False
    output = json.dumps(result, indent=2) + "\n"
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(output)
    print(output, end="")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
