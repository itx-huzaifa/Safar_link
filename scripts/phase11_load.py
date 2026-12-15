"""Run a scaled Locust baseline and 3x workload against isolated API fixtures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import threading
import time
import re
from uuid import uuid4

import psutil

from backend.app.database import load_environment, mongo_client, sqlserver_connection
from scripts.initialize_schema import application_database
from scripts.verify_api import cleanup

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "phase11"
TABLES = ("Passenger", "Bus", "Terminal", "Route", "Route_Segment", "Trip", "Trip_Seat", "Booking", "Payment")
COLLECTIONS = ("Booking_Activity", "Payment_Event", "Passenger_Review")


def application_counts() -> dict:
    with sqlserver_connection(database=application_database(), timeout=60) as conn, conn.cursor() as cur:
        sql = {}
        for table in TABLES:
            cur.execute(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")
            sql[table] = int(cur.fetchone()[0])
    with mongo_client() as client:
        db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
        mongo = {name: int(db[name].count_documents({})) for name in COLLECTIONS}
        ping = client.admin.command("ping")["ok"]
    return {"sql": sql, "sql_total": sum(sql.values()), "mongo": mongo,
            "mongo_total": sum(mongo.values()), "total": sum(sql.values()) + sum(mongo.values()),
            "mongo_ping": int(ping)}


def create_fixture() -> dict:
    token = uuid4().hex
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with sqlserver_connection(database=application_database(), timeout=120) as conn:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT TOP(1) passenger_id FROM dbo.Passenger ORDER BY passenger_id")
            passenger_id = int(cur.fetchone()["passenger_id"])
            cur.execute("INSERT dbo.Bus(registration_no,vehicle_label,service_class,home_region,operational_status) OUTPUT INSERTED.bus_id VALUES(%s,%s,'STANDARD','Lahore','ACTIVE')",
                        (f"P11-{token[:12]}", "Phase 11 load-test bus"))
            bus_id = int(cur.fetchone()["bus_id"])
            cur.execute("INSERT dbo.Terminal(terminal_code,terminal_name,region,address) OUTPUT INSERTED.terminal_id VALUES(%s,%s,'Lahore','Load test fixture')",
                        (f"P11A-{token[:10]}", "P11 Load Origin"))
            terminal_a = int(cur.fetchone()["terminal_id"])
            cur.execute("INSERT dbo.Terminal(terminal_code,terminal_name,region,address) OUTPUT INSERTED.terminal_id VALUES(%s,%s,'Islamabad','Load test fixture')",
                        (f"P11B-{token[:10]}", "P11 Load Destination"))
            terminal_b = int(cur.fetchone()["terminal_id"])
            cur.execute("INSERT dbo.Route(route_code,route_name,owner_region,route_status) OUTPUT INSERTED.route_id VALUES(%s,'Phase 11 isolated load route','Lahore','ACTIVE')",
                        (f"P11R-{token[:10]}",))
            route_id = int(cur.fetchone()["route_id"])
            cur.execute("INSERT dbo.Route_Segment(route_id,segment_no,from_terminal_id,to_terminal_id,distance_km,planned_minutes) VALUES(%s,1,%s,%s,375,300)",
                        (route_id, terminal_a, terminal_b))
            departure = now + timedelta(days=3)
            cur.execute("INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at,trip_status) OUTPUT INSERTED.trip_id VALUES(%s,%s,%s,%s,'SCHEDULED')",
                        (route_id, bus_id, departure, departure + timedelta(hours=5)))
            trip_id = int(cur.fetchone()["trip_id"])
            cur.executemany("INSERT dbo.Trip_Seat(trip_id,seat_no,seat_label,seat_class,list_fare) VALUES(%s,%s,%s,'STANDARD',1250.00)",
                            [(trip_id, i, f"P11-{i}") for i in (1, 2, 3)])
        conn.commit()
    return {"token": token, "passenger_id": passenger_id, "bus_id": bus_id,
            "terminal_ids": [terminal_a, terminal_b], "route_id": route_id, "trip_id": trip_id,
            "origin": "P11 Load Origin", "destination": "P11 Load Destination",
            "departure_date": departure.date().isoformat()}


def bytes_for(value: str) -> int:
    match = re.fullmatch(r"\s*([0-9.]+)\s*(B|kB|KiB|MB|MiB|GB|GiB)\s*", value)
    if not match:
        raise ValueError("Unrecognized Docker memory unit")
    number, unit = match.groups()
    scale = {"B": 1, "kB": 1024, "KiB": 1024, "MB": 1024**2, "MiB": 1024**2,
             "GB": 1024**3, "GiB": 1024**3}[unit]
    return int(float(number) * scale)


class ResourceSampler:
    def __init__(self, locust_pid: int):
        self.locust_pid = locust_pid
        self.stop_event = threading.Event()
        self.samples: list[dict] = []
        self.thread = threading.Thread(target=self._sample, daemon=True)

    def start(self):
        psutil.cpu_percent(interval=None)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=10)
        return summarize_resources(self.samples)

    def _sample(self):
        while not self.stop_event.wait(4):
            sample = {"captured_at": datetime.now(timezone.utc).isoformat(),
                      "host_cpu_percent": psutil.cpu_percent(interval=None),
                      "host_available_memory_bytes": psutil.virtual_memory().available}
            try:
                process = psutil.Process(self.locust_pid)
                sample["locust_rss_bytes"] = process.memory_info().rss
            except psutil.Error:
                sample["locust_rss_bytes"] = None
            try:
                result = subprocess.run(["docker", "stats", "--no-stream", "--format",
                                         "{{.Name}};{{.CPUPerc}};{{.MemUsage}}"],
                                        capture_output=True, text=True, timeout=10, check=True)
                containers = []
                for row in result.stdout.splitlines():
                    name, cpu, memory = row.split(";", 2)
                    if not name.startswith("safarlink-express-"):
                        continue
                    used = memory.split(" / ", 1)[0]
                    containers.append({"name": name, "cpu_percent": float(cpu.rstrip("%")),
                                       "memory_bytes": bytes_for(used)})
                sample["project_container_memory_bytes"] = sum(item["memory_bytes"] for item in containers)
                sample["project_container_cpu_percent_sum"] = sum(item["cpu_percent"] for item in containers)
                sample["largest_container_memory"] = max(containers, key=lambda x: x["memory_bytes"], default=None)
            except Exception as error:
                sample["docker_stats_error_type"] = type(error).__name__
            self.samples.append(sample)


def summarize_resources(samples: list[dict]) -> dict:
    if not samples:
        return {"samples": 0}
    cpu = [s["host_cpu_percent"] for s in samples]
    avail = [s["host_available_memory_bytes"] for s in samples]
    rss = [s["locust_rss_bytes"] for s in samples if s.get("locust_rss_bytes") is not None]
    container = [s["project_container_memory_bytes"] for s in samples if "project_container_memory_bytes" in s]
    container_cpu = [s["project_container_cpu_percent_sum"] for s in samples if "project_container_cpu_percent_sum" in s]
    largest = max((s.get("largest_container_memory") for s in samples if s.get("largest_container_memory")),
                  key=lambda x: x["memory_bytes"], default=None)
    return {"samples": len(samples), "host_cpu_average_percent": round(statistics.mean(cpu), 2),
            "host_cpu_peak_percent": round(max(cpu), 2),
            "minimum_host_available_memory_gib": round(min(avail) / 1024**3, 3),
            "peak_locust_rss_mib": round(max(rss) / 1024**2, 2) if rss else None,
            "peak_project_container_memory_gib": round(max(container) / 1024**3, 3) if container else None,
            "peak_project_container_cpu_percent_sum": round(max(container_cpu), 2) if container_cpu else None,
            "largest_container_observed": largest}


def run_load(name: str, users: int, seat_no: int, fixture: dict, base_url: str, duration_seconds: int) -> dict:
    prefix = EVIDENCE / name
    outcomes_path = EVIDENCE / f"{name}_outcomes.json"
    env = os.environ.copy()
    env.update({"SAFARLINK_LOAD_TRIP_ID": str(fixture["trip_id"]),
                "SAFARLINK_LOAD_SEAT_NO": str(seat_no),
                "SAFARLINK_LOAD_ORIGIN": fixture["origin"],
                "SAFARLINK_LOAD_DESTINATION": fixture["destination"],
                "SAFARLINK_LOAD_DATE": fixture["departure_date"],
                "SAFARLINK_LOAD_OUTCOMES_FILE": str(outcomes_path)})
    locustfile = ROOT / "load_testing" / "locustfile.py"
    command = [sys.executable, "-m", "locust", "-f", str(locustfile), "--headless",
               "--host", base_url, "-u", str(users), "-r", str(users),
               "-t", f"{duration_seconds}s", "--only-summary", "--csv", str(prefix),
               "--csv-full-history", "--loglevel", "WARNING"]
    process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    sampler = ResourceSampler(process.pid)
    sampler.start()
    began = time.monotonic()
    try:
        stdout, stderr = process.communicate(timeout=duration_seconds + 90)
    except subprocess.TimeoutExpired:
        process.kill(); stdout, stderr = process.communicate()
        raise TimeoutError(f"Locust {name} run exceeded its safety timeout")
    resources = sampler.stop()
    csv_path = Path(str(prefix) + "_stats.csv")
    outcomes = json.loads(outcomes_path.read_text()) if outcomes_path.exists() else {}
    stats_rows = []
    if csv_path.exists():
        import csv
        with csv_path.open(newline="") as file:
            stats_rows = list(csv.DictReader(file))
    elapsed = time.monotonic() - began
    secret_values = [os.environ.get(key, "") for key in ("SQLSERVER_PASSWORD", "MONGO_ROOT_PASSWORD",
                      "MONGO_CLUSTER_KEY", "PASSENGER_API_TOKEN", "ADMIN_API_TOKEN")]
    def redact(text: str) -> str:
        for secret in secret_values:
            if secret:
                text = text.replace(secret, "[redacted]")
        return text
    requests = int(outcomes.get("locust_requests", 0))
    failures = int(outcomes.get("locust_failures", 0))
    return {"users": users, "spawn_rate_per_second": users, "duration_seconds": duration_seconds,
            "wall_seconds_including_locust_startup": round(elapsed, 3),
            "success_rate_percent": round(100 * (requests - failures) / requests, 3) if requests else None,
            "exit_code": process.returncode, "metrics": outcomes, "resources": resources,
            "stats_csv": csv_path.name, "stats_rows": stats_rows,
            "locust_stdout_summary": redact(stdout[-3000:]),
            "stderr_tail": redact(stderr[-1000:]), "command_no_secrets": command}


def start_api() -> tuple[subprocess.Popen, str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0)); port = listener.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app.main:app",
                                "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                               cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    import urllib.request
    for _ in range(60):
        try:
            with urllib.request.urlopen(base + "/health", timeout=1) as response:
                if response.status == 200:
                    return process, base
        except Exception:
            if process.poll() is not None:
                break
            time.sleep(0.25)
    process.terminate(); process.wait(timeout=10)
    raise RuntimeError("FastAPI did not start for the load test")


def project_health() -> dict:
    result = subprocess.run(["docker", "compose", "ps", "--format", "json"], cwd=ROOT,
                            capture_output=True, text=True, timeout=20, check=True)
    rows = []
    for line in result.stdout.splitlines():
        if line.strip():
            value = json.loads(line)
            rows.extend(value if isinstance(value, list) else [value])
    return {"services": len(rows), "all_running_healthy": len(rows) == 11 and
            all(r.get("State") == "running" and r.get("Health") == "healthy" for r in rows),
            "states": {r.get("Service"): {"state": r.get("State"), "health": r.get("Health")} for r in rows}}


def main():
    load_environment()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    result = {"captured_at": datetime.now(timezone.utc).isoformat(), "status": "running",
              "capacity": {"host_cores": psutil.cpu_count(logical=True),
                           "host_total_memory_gib": round(psutil.virtual_memory().total / 1024**3, 2),
                           "host_available_memory_before_gib": round(psutil.virtual_memory().available / 1024**3, 2),
                           "disk_free_gib": round(psutil.disk_usage(ROOT).free / 1024**3, 2)},
              "workload_assumption": {"proposal_searches_per_second": 2000,
                  "proposal_hold_attempts_per_second": 150,
                  "proposal_total_operations_per_second": 2150,
                  "mix_task_weights": {"search": 40, "seat_hold": 3},
                  "per_user_pacing_seconds": 1,
                  "baseline_users": 5, "three_x_users": 15,
                  "baseline_scaled_peak_fraction": round(5 / 2150, 6),
                  "three_x_scaled_peak_fraction": round(15 / 6450, 6),
                  "interpretation": "The 5-user baseline and 15-user 3x run preserve the proposal's 40:3 operation mix but represent about 0.233% and 0.698% of its 2,150 and 6,450 operations/sec. This is a locally scaled workload, not a peak-capacity test."}}
    before = application_counts()
    fixture = create_fixture()
    process = None
    try:
        process, base_url = start_api()
        result["baseline"] = run_load("baseline", 5, 1, fixture, base_url, 60)
        result["three_x"] = run_load("three_x", 15, 2, fixture, base_url, 60)
        result["status"] = "passed" if result["baseline"]["exit_code"] == 0 and result["three_x"]["exit_code"] == 0 else "failed"
    except Exception as error:
        result["status"] = "failed"
        result["error_type"] = type(error).__name__
    finally:
        if process:
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        cleanup(fixture)
    after = application_counts()
    result["dataset_before"] = before
    result["dataset_after"] = after
    result["dataset_preserved"] = before == after and before["total"] == 821184
    result["unrelated_services_stopped"] = False
    result["cluster_after"] = project_health()
    phase8 = json.loads((ROOT / "evidence/phase8/phase8_results.json").read_text())
    partition = phase8["networkPartition"]
    result["phase8_failure_reuse"] = {
        "source": "evidence/phase8/phase8_results.json",
        "logical_region": partition["logicalRegion"],
        "controlled_partition_seconds": partition["partitionDurationSeconds"],
        "karachi_majority_write_during_partition": partition["majorityWriteDuringSitePartition"],
        "partitioned_region_read": partition["partitionedRegionRead"],
        "unaffected_region_read_available": partition["unaffectedRegionReadAvailable"],
        "unaffected_region_read_error": partition["unaffectedRegionReadError"],
        "uncertain_write_outcome_after_healing": partition["uncertainWriteOutcomeAfterHealing"],
        "cluster_restored_healthy": phase8["clusterRestoredHealthy"],
        "dataset_preserved": phase8["datasetPreserved"],
        "limitation": "Phase 8 used discrete requests during the partition, not a continuous availability probe; an availability percentage is unavailable.",
    }
    result["complete"] = (result["status"] == "passed" and result["dataset_preserved"]
                           and result["cluster_after"]["all_running_healthy"])
    result["status"] = "passed" if result["complete"] else "failed"
    (EVIDENCE / "load_results.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
    print(json.dumps({"status": result["status"], "dataset_preserved": result["dataset_preserved"],
                      "baseline_requests": result.get("baseline", {}).get("metrics", {}).get("locust_requests"),
                      "three_x_requests": result.get("three_x", {}).get("metrics", {}).get("locust_requests"),
                      "all_containers_healthy": result["cluster_after"]["all_running_healthy"]}, indent=2))
    if not result["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
