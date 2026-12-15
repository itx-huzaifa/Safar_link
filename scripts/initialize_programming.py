"""Install relational programming objects and the API event outbox."""

import json
import re

from backend.app.database import sqlserver_connection
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database

EXPECTED = {
    "vw_TripAvailability": "V", "vw_BookingPaymentSummary": "V", "fn_RefundableAmount": "FN",
    "usp_HoldSeat": "P", "usp_ConfirmBooking": "P", "tr_Booking_StatusGuard": "TR", "tr_Payment_FinancialGuard": "TR",
}


def initialize():
    with sqlserver_connection(database=application_database(), timeout=120) as connection:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET ANSI_NULLS ON; SET QUOTED_IDENTIFIER ON; SET XACT_ABORT ON")
                for name in ("views", "function", "triggers", "procedures", "api_outbox"):
                    source = (ROOT / "sqlserver/programming" / (name + ".sql")).read_text()
                    for batch in re.split(r"(?im)^\s*GO\s*$", source):
                        if batch.strip():
                            cursor.execute(batch)
                cursor.execute("SELECT name,type FROM sys.objects WHERE schema_id=SCHEMA_ID('dbo') AND type IN ('V','P','FN','TR') AND is_ms_shipped=0")
                actual = {name: kind.strip() for name, kind in cursor.fetchall()}
                if actual != EXPECTED:
                    raise ValueError("Programming object inventory differs from the seven expected objects")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    with sqlserver_connection(database=application_database(), timeout=30) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT CASE WHEN OBJECT_ID(N'dbo.ApiEventOutbox',N'U') IS NULL THEN 0 ELSE 1 END")
        outbox_installed = bool(cursor.fetchone()[0])
    if not outbox_installed:
        raise RuntimeError("API event outbox table was not installed")
    return {"status": "passed", "database": application_database(), "objects": actual,
            "api_event_outbox": outbox_installed,
            "mode": "CREATE OR ALTER plus idempotent outbox creation; no business row updates or new indexes"}


def main():
    try:
        print(json.dumps(initialize(), indent=2))
    except Exception as error:
        print(json.dumps({"status": "failed", "error_type": type(error).__name__,
                          "message": "Installation rolled back; inspect schema and SQL scripts privately."}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
