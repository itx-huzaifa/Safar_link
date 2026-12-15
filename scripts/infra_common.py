"""Small shared helpers for the fixed Phase 2 topology."""

import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "safarlink-express"
TOPOLOGY = json.loads((ROOT / "mongodb" / "topology.json").read_text())
REPLICA_SETS = TOPOLOGY["shards"]
COMPOSE = ["docker", "compose", "--project-directory", str(ROOT), "-f", str(ROOT / "compose.yaml")]


def run(command: list[str], timeout: int = 60) -> str:
    """Capture output; avoid including connection errors or environment in logs."""
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Command failed (exit {result.returncode}); inspect service health privately")
    return result.stdout.strip()


def mongo_script(service: str, filename: str, replica_set: str | None = None) -> dict:
    command = [*COMPOSE, "exec", "-T"]
    if replica_set:
        command.extend(["-e", f"REPLICA_SET={replica_set}"])
    command.extend([
        service, "mongosh", "--quiet", "--norc",
        "--host", "127.0.0.1", "--port", "27017",
        "--file", f"/opt/safarlink/mongodb/{filename}",
    ])
    return json.loads(run(command, timeout=180))
