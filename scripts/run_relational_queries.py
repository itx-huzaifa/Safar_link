"""Run five read-only analytics queries with bounded, validated reporting inputs."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import time

from backend.app.database import sqlserver_connection
from data_generation.common import REGIONS, save_json
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database

QUERIES = sorted((ROOT / "sqlserver/queries").glob("[0-9][0-9]_*.sql"))
HEADER = """SET NOCOUNT ON;
DECLARE @region varchar(50)=%s,@as_of datetime2(3)=%s;
IF @region IS NOT NULL AND @region COLLATE Latin1_General_100_BIN2 NOT IN ('Lahore','Islamabad','Karachi')
    THROW 51060,'Unknown logical region.',1;
IF @as_of IS NULL THROW 51061,'A UTC reporting cutoff is required.',1;
"""


def execute_query(cursor, path: Path, *, region=None, as_of=datetime(2026, 1, 1)):
    began = time.perf_counter()
    cursor.execute(HEADER + path.read_text(), (region, as_of))
    columns = [column[0] for column in cursor.description]
    rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return {"file": str(path.relative_to(ROOT)), "rows": rows, "row_count": len(rows),
            "seconds": time.perf_counter() - began}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", choices=REGIONS)
    parser.add_argument("--as-of", default="2026-01-01T00:00:00", help="UTC cutoff; fixed dataset snapshot by default")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/phase5_queries.json")
    args = parser.parse_args()
    cutoff = datetime.fromisoformat(args.as_of)
    if cutoff.tzinfo is not None:
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
    result = {"captured_at": datetime.now(timezone.utc).isoformat(), "region": args.region,
              "as_of_utc": cutoff.isoformat(), "currency": "PKR", "queries": [], "status": "running"}
    try:
        with sqlserver_connection(database=application_database(), timeout=120) as connection:
            cursor = connection.cursor()
            for path in QUERIES:
                result["queries"].append(execute_query(cursor, path, region=args.region, as_of=cutoff))
                save_json(args.output, result)
        result["status"] = "passed"
    except Exception as error:
        result.update(status="failed", error_type=type(error).__name__)
        save_json(args.output, result)
        raise SystemExit(1) from None
    save_json(args.output, result)
    for query in result["queries"]:
        print(f"{query['file']}: {query['row_count']} rows in {query['seconds']:.3f}s")


if __name__ == "__main__":
    main()
