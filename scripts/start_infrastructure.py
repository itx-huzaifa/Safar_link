"""Resource-gated cluster startup and repeatable administrative initialization."""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import time

from backend.app.database import load_environment, required_setting
from scripts.infra_common import COMPOSE, PROJECT, REPLICA_SETS, ROOT, mongo_script, run

GIB = 1024 ** 3


def memory_bytes(value: str) -> int:
    amount, unit = re.fullmatch(r"([\d.]+)\s*([A-Za-z]+)", value.strip()).groups()
    factors = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": GIB,
               "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3}
    return int(float(amount) * factors[unit])


def preflight() -> dict:
    load_environment()
    for name in ("SQLSERVER_USER", "SQLSERVER_PASSWORD", "MONGO_ROOT_USERNAME", "MONGO_ROOT_PASSWORD", "MONGO_CLUSTER_KEY"):
        required_setting(name)
    if os.environ["SQLSERVER_USER"] != "sa":
        raise RuntimeError("Phase 2 bootstraps SQL Server's sa account; SQLSERVER_USER must be sa")
    # Expanded config contains secrets: use it only in memory, never in output.
    config = json.loads(run([*COMPOSE, "config", "--format", "json"]))
    cluster_limit_bytes = sum(int(service["mem_limit"]) for service in config["services"].values())
    info = json.loads(run(["docker", "info", "--format", "{{json .}}"], timeout=30))
    if info["Architecture"] not in {"x86_64", "amd64"}:
        raise RuntimeError("This SQL Server image requires an x86_64 Docker host")
    own = set(run(["docker", "ps", "--filter", f"label=com.docker.compose.project={PROJECT}", "--format", "{{.Names}}" ]).splitlines())
    stats = run(["docker", "stats", "--no-stream", "--format", "{{json .}}"], timeout=45)
    other_usage = sum(memory_bytes(item["MemUsage"].split("/")[0])
                      for line in stats.splitlines() if line
                      for item in [json.loads(line)] if item["Name"] not in own)
    required = cluster_limit_bytes + other_usage + GIB  # leave VM/daemon headroom
    free_disk = shutil.disk_usage(ROOT).free
    # Local host ports matter only with the local Docker Desktop/Unix endpoint.
    context = json.loads(run(["docker", "context", "inspect"], timeout=30))[0]
    endpoint = os.environ.get("DOCKER_HOST", context["Endpoints"]["docker"]["Host"])
    local = endpoint.startswith("unix://")
    if local and not own:
        for variable, default in (("SQLSERVER_PORT", "1433"), ("MONGODB_PORT", "27027")):
            with socket.socket() as probe:
                try:
                    probe.bind(("127.0.0.1", int(os.environ.get(variable, default))))
                except OSError:
                    raise RuntimeError(f"Host port for {variable} is unavailable") from None
    result = {
        "dockerCPUs": info["NCPU"], "dockerMemoryGiB": round(info["MemTotal"] / GIB, 3),
        "unrelatedContainerMemoryGiB": round(other_usage / GIB, 3),
        "configuredClusterMemoryCeilingGiB": cluster_limit_bytes / GIB,
        "requiredDockerMemoryGiBIncludingHeadroom": round(required / GIB, 3),
        "workspaceFreeDiskGiB": round(free_disk / GIB, 3),
        "capacitySufficient": info["MemTotal"] >= required and info["NCPU"] >= 4 and free_disk >= 12 * GIB,
        "note": "Ceilings and headroom are planning budgets, not measured cluster consumption",
    }
    memory = {}
    with open("/proc/meminfo") as source:
        for line in source:
            key, value = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                memory[key] = int(value.split()[0]) * 1024
    result["hostMemoryGiB"] = round(memory["MemTotal"] / GIB, 3)
    result["hostAvailableMemoryGiB"] = round(memory["MemAvailable"] / GIB, 3)
    print(json.dumps(result, indent=2), flush=True)
    if not result["capacitySufficient"]:
        raise RuntimeError("Insufficient capacity: increase Docker memory or use a sufficiently provisioned Docker host; no services were started")
    return result


def wait_for_primary(replica_set: dict) -> str:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        command = [*COMPOSE, "exec", "-T", replica_set["members"][0], "mongosh", "--quiet", "--norc",
                   "--eval", "print(JSON.stringify(db.adminCommand({hello:1}).primary || null))"]
        try:
            primary = json.loads(run(command, timeout=15))
            if primary and primary.split(":")[0] in replica_set["members"]:
                return primary.split(":")[0]
        except (RuntimeError, ValueError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    raise RuntimeError(f"No primary elected for {replica_set['name']} within 120 seconds")


def start() -> None:
    preflight()  # must succeed before pulling images or creating containers
    run([*COMPOSE, "config", "--quiet"])
    print("Pulling the two pinned database images...", flush=True)
    subprocess.run([*COMPOSE, "pull", "--quiet", "--policy", "missing"], cwd=ROOT, check=True)
    services = ["sqlserver", *(member for replica_set in REPLICA_SETS for member in replica_set["members"])]
    subprocess.run([*COMPOSE, "up", "-d", "--wait", "--wait-timeout", "240", *services], cwd=ROOT, check=True)
    for replica_set in REPLICA_SETS:
        mongo_script(replica_set["members"][0], "init-replica.js", replica_set["name"])
        primary = wait_for_primary(replica_set)
        # Cluster-wide users are created through mongos, shard-local admins locally.
        if not replica_set["configServer"]:
            mongo_script(primary, "create-admin.js")
        print(f"Initialized {replica_set['name']}", flush=True)
    subprocess.run([*COMPOSE, "up", "-d", "--wait", "--wait-timeout", "180", "mongos"], cwd=ROOT, check=True)
    mongo_script("mongos", "create-admin.js")
    print(json.dumps(mongo_script("mongos", "configure-sharding.js"), indent=2))
    print("Startup finished. Run python -m scripts.verify_infrastructure for validation.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="assess capacity without changing Docker state")
    options = parser.parse_args()
    try:
        preflight() if options.check_only else start()
    except (RuntimeError, ValueError, subprocess.SubprocessError) as error:
        # Command arguments never contain credentials; don't print driver tracebacks.
        print(f"Infrastructure setup stopped: {error}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
