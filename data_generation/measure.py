"""Actual point-in-time resource and storage measurements (no benchmark estimates)."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil

from backend.app.database import mongo_client, sqlserver_connection
from data_generation.common import COLLECTIONS, save_json
from scripts.infra_common import COMPOSE, ROOT, TOPOLOGY, run
from scripts.initialize_schema import application_database
from scripts.start_infrastructure import memory_bytes


def measure():
    memory = {key: int(value.strip().split()[0]) * 1024 for key, value in
              (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
    disk = shutil.disk_usage(ROOT)
    result = {"captured_at": datetime.now(timezone.utc).isoformat(),
              "host": {"ram_total_bytes": memory["MemTotal"], "ram_available_bytes": memory["MemAvailable"],
                       "disk_total_bytes": disk.total, "disk_free_bytes": disk.free},
              "docker": json.loads(run(["docker", "info", "--format", '{"cores":{{.NCPU}},"ram_bytes":{{.MemTotal}}}']))}
    identifiers = run([*COMPOSE, "ps", "-q"]).splitlines()
    result["containers"] = [json.loads(raw) for raw in run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *identifiers], timeout=45).splitlines()]
    result["container_memory_bytes"] = sum(memory_bytes(item["MemUsage"].split("/")[0]) for item in result["containers"])
    # du measures allocated file blocks, including journals, oplogs, system DBs
    # and all replica copies. It differs from logical application storage.
    result["persistent_volume_allocated_bytes"] = {}
    for service in [member for shard in TOPOLOGY["shards"] for member in shard["members"]] + ["sqlserver"]:
        path = "/var/opt/mssql" if service == "sqlserver" else "/data/db"
        raw = run([*COMPOSE, "exec", "-T", service, "du", "-sk", path])
        result["persistent_volume_allocated_bytes"][service] = int(raw.split()[0]) * 1024
    result["all_project_volumes_allocated_bytes"] = sum(result["persistent_volume_allocated_bytes"].values())
    with sqlserver_connection(database=application_database(), timeout=120) as connection:
        cursor = connection.cursor(as_dict=True)
        cursor.execute("SELECT name,type_desc,CAST(size AS bigint)*8192 AS allocated_bytes, CAST(FILEPROPERTY(name,'SpaceUsed') AS bigint)*8192 AS used_bytes FROM sys.database_files")
        result["sql_files"] = cursor.fetchall()
        cursor.execute("SELECT total_log_size_in_bytes, used_log_space_in_bytes, used_log_space_in_percent FROM sys.dm_db_log_space_usage")
        result["sql_log"] = cursor.fetchone()
        cursor.execute("SELECT t.name, SUM(p.reserved_page_count)*8192 AS reserved_bytes, SUM(p.used_page_count)*8192 AS used_bytes FROM sys.dm_db_partition_stats p JOIN sys.tables t ON p.object_id=t.object_id GROUP BY t.name ORDER BY t.name")
        result["sql_tables_including_indexes"] = cursor.fetchall()
    with mongo_client() as client:
        database = client[os.environ.get("MONGODB_DATABASE", "safarlink")]
        result["mongo_collections"] = {}
        for name in COLLECTIONS:
            result["mongo_collections"][name] = list(database[name].aggregate([
                {"$collStats": {"storageStats": {}}},
                {"$project": {"shard": 1, "count": "$storageStats.count", "logical_bytes": "$storageStats.size",
                              "allocated_bytes": "$storageStats.storageSize", "index_bytes": "$storageStats.totalIndexSize"}}
            ]))
    result["measurement_limits"] = "Point-in-time snapshots; docker stats excludes reclaimable cache, not peak RSS. Volume du includes all replicas/system databases/journals/oplogs. Mongo logical collection bytes count one primary copy, not replication overhead. No volume compaction or checkpoint forced."
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = measure()
    except Exception as error:
        save_json(args.output, {"status": "failed", "error_type": type(error).__name__})
        raise SystemExit(1) from None
    save_json(args.output, result)
    print(json.dumps({"output": str(args.output), "status": "passed",
                      "container_memory_gib": result["container_memory_bytes"] / 1024**3,
                      "volumes_gib": result["all_project_volumes_allocated_bytes"] / 1024**3}, indent=2))


if __name__ == "__main__":
    main()
