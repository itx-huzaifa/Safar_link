"""Shared formats: explicit keys, typed SQL rows, and deterministic JSON artifacts."""

from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path

from scripts.infra_common import ROOT

COUNTS = dict(Passenger=50_000, Bus=120, Terminal=9, Route=15, Route_Segment=40,
              Trip=5_000, Trip_Seat=200_000, Booking=120_000, Payment=126_000,
              Booking_Activity=200_000, Payment_Event=100_000, Passenger_Review=20_000)
REGIONS = ("Lahore", "Islamabad", "Karachi")
# Column order is explicit. Computed ROWVERSION columns are never inserted.
TABLES = {
    "Passenger": "passenger_id full_name email phone home_region created_at",
    "Bus": "bus_id registration_no vehicle_label service_class home_region operational_status",
    "Terminal": "terminal_id terminal_code terminal_name region address",
    "Route": "route_id route_code route_name owner_region route_status",
    "Route_Segment": "route_id segment_no from_terminal_id to_terminal_id distance_km planned_minutes",
    "Trip": "trip_id route_id bus_id departure_at arrival_at trip_status",
    "Trip_Seat": "trip_id seat_no seat_label seat_class list_fare",
    "Booking": "booking_id booking_reference passenger_id trip_id seat_no quoted_fare booking_status created_at hold_expires_at confirmed_at cancelled_at released_at",
    "Payment": "payment_id booking_id operation_kind amount payment_status gateway_provider gateway_event_id failure_code created_at settled_at",
}
TABLES = {name: columns.split() for name, columns in TABLES.items()}
DECIMALS = {"distance_km", "list_fare", "quoted_fare", "amount"}
DATES = {"created_at", "departure_at", "arrival_at", "hold_expires_at", "confirmed_at", "cancelled_at", "released_at", "settled_at"}
IDENTITY = set(TABLES) - {"Trip_Seat", "Route_Segment"}
COLLECTIONS = tuple(name for name in COUNTS if name not in TABLES)
DEFAULT_OUTPUT = ROOT / "data_generation/output"
PROPERTY = "SafarLink_Phase4"


def encode(value):
    if isinstance(value, Decimal):
        return format(value, ".2f")
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds")
    raise TypeError(type(value).__name__)


def line(value) -> str:
    return json.dumps(value, default=encode, ensure_ascii=False, separators=(",", ":")) + "\n"


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def read_sql(path: Path, table: str):
    with path.open(encoding="utf-8") as stream:
        for raw in stream:
            values = json.loads(raw)
            yield tuple(Decimal(value) if column in DECIMALS and value is not None else
                        datetime.fromisoformat(value) if column in DATES and value is not None else value
                        for column, value in zip(TABLES[table], values, strict=True))


def batches(iterable, size=1000):
    batch = []
    for item in iterable:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def save_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, default=str) + "\n")
    temporary.replace(path)


def checked_manifest(directory: Path):
    manifest = json.loads((directory / "manifest.json").read_text())
    if manifest["format_version"] != 1 or manifest["counts"] != COUNTS:
        raise ValueError("Artifact targets differ from the Phase 4 specification")
    if set(manifest["sha256"]) != {name + ".jsonl" for name in COUNTS}:
        raise ValueError("Manifest must cover all twelve artifact files")
    for name, expected in manifest["sha256"].items():
        if digest(directory / name) != expected:
            raise ValueError(f"Artifact hash mismatch: {name}")
    return manifest
