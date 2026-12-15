"""Only explicitly named Phase 6 nonunique indexes can be created/dropped here."""

import argparse
import json
from pathlib import Path

from backend.app.database import sqlserver_connection
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database

DEFINITIONS = {
    "booking_trip": {"table": "Booking", "name": "IX_P6_Booking_TripStatus",
        "body": "(trip_id,booking_status) INCLUDE(passenger_id,seat_no,quoted_fare,created_at,booking_reference)"},
    "payment_booking": {"table": "Payment", "name": "IX_P6_Payment_BookingStatus",
        "body": "(booking_id,payment_status) INCLUDE(operation_kind,amount,settled_at)"},
    "refund": {"table": "Payment", "name": "IX_P6_Payment_Refund",
        "body": "(booking_id) INCLUDE(amount,settled_at) WHERE operation_kind='REFUND' AND payment_status='SUCCEEDED'"},
    "passenger_recent": {"table": "Booking", "name": "IX_P6_Booking_PassengerRecent",
        "body": "(passenger_id,created_at DESC,booking_id DESC) INCLUDE(booking_reference,trip_id,seat_no,quoted_fare,booking_status,hold_expires_at,confirmed_at,cancelled_at,released_at)"},
    "payment_date": {"table": "Payment", "name": "IX_P6_Payment_Settled",
        "body": "(settled_at,payment_id) INCLUDE(booking_id,operation_kind,amount,payment_status)"},
}
QUERY_INDEXES = {"q1": ["booking_trip", "payment_booking"], "q2": ["payment_date"],
                 "q3": ["refund"], "q4": ["passenger_recent"], "q5": ["payment_date"]}
MANIFEST = ROOT / "query_optimization/retained_indexes.json"
SETTINGS = """SET ANSI_NULLS ON; SET QUOTED_IDENTIFIER ON; SET ANSI_PADDING ON;
SET ANSI_WARNINGS ON; SET ARITHABORT ON; SET CONCAT_NULL_YIELDS_NULL ON; SET NUMERIC_ROUNDABORT OFF;"""


def retained_keys():
    return json.loads(MANIFEST.read_text())["retained_keys"] if MANIFEST.exists() else []


def create_sql(key, *, schema="dbo", table=None):
    item = DEFINITIONS[key]
    # schema/table overrides are internal fixed experiment identifiers, never user input.
    return f"CREATE NONCLUSTERED INDEX [{item['name']}] ON [{schema}].[{table or item['table']}] {item['body']};"


def exists(cursor, key):
    item = DEFINITIONS[key]
    cursor.execute("SELECT is_primary_key,is_unique_constraint,is_unique FROM sys.indexes WHERE object_id=OBJECT_ID(%s) AND name=%s",
                   ("dbo." + item["table"], item["name"]))
    return cursor.fetchone()


def create(cursor, keys):
    cursor.execute(SETTINGS)
    for key in keys:
        if exists(cursor, key) is None:
            cursor.execute(create_sql(key))


def drop(cursor, keys):
    for key in keys:
        item = DEFINITIONS[key]
        current = exists(cursor, key)
        if current is not None:
            if any(current):
                raise ValueError("Refusing to drop any unique/constraint index")
            cursor.execute(f"DROP INDEX [{item['name']}] ON dbo.[{item['table']}]")


def catalog(cursor):
    cursor.execute("""SELECT OBJECT_NAME(i.object_id),i.name,i.is_primary_key,i.is_unique_constraint,i.is_unique,i.has_filter
        FROM sys.indexes i JOIN sys.tables t ON t.object_id=i.object_id
        WHERE t.schema_id=SCHEMA_ID('dbo') AND i.index_id>0 ORDER BY 1,2""")
    return cursor.fetchall()


def validate_inventory(cursor):
    actual = catalog(cursor)
    expected_extra = {(DEFINITIONS[key]["table"], DEFINITIONS[key]["name"]) for key in retained_keys()}
    performance = {(row[0], row[1]) for row in actual if row[1].startswith("IX_P6_")}
    baseline = [row for row in actual if not row[1].startswith("IX_P6_")]
    recorded = json.loads((ROOT / "query_optimization/correctness_indexes.json").read_text())
    expected_base = {(item['table_name'], item['name'], item['is_primary_key'], item['is_unique_constraint'],
                      item['is_unique'], item['has_filter']) for item in recorded}
    if set(baseline) != expected_base or performance != expected_extra:
        raise ValueError("Correctness/approved-performance index inventory differs from the recorded phase state")
    return {"total": len(actual), "correctness": len(baseline), "retained_performance": len(performance)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True, help="Create only the measured retained index set")
    parser.parse_args()
    with sqlserver_connection(database=application_database(), autocommit=True, timeout=120) as connection:
        cursor = connection.cursor()
        create(cursor, retained_keys())
        print(json.dumps(validate_inventory(cursor), indent=2))


if __name__ == "__main__":
    main()
