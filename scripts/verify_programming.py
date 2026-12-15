"""Capture live catalogs, five query outputs, supplied test results and dataset preservation."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import xml.etree.ElementTree as ET

from backend.app.database import sqlserver_connection
from data_generation.common import DEFAULT_OUTPUT, save_json
from data_generation.verify import verify as verify_dataset
from scripts.initialize_programming import EXPECTED
from scripts.initialize_schema import application_database
from scripts.run_relational_queries import QUERIES, execute_query
from query_optimization.indexes import validate_inventory


def verify(output: Path, tests_xml: Path, dataset_dir: Path):
    began=time.perf_counter()
    result={"captured_at":datetime.now(timezone.utc).isoformat(),"status":"verifying","stage":"catalog"}
    save_json(output,result)
    with sqlserver_connection(database=application_database(),timeout=120) as connection:
        with connection.cursor(as_dict=True) as cursor:
            cursor.execute("""SELECT o.name,RTRIM(o.type) type,m.definition,m.uses_ansi_nulls,m.uses_quoted_identifier
                FROM sys.objects o JOIN sys.sql_modules m ON m.object_id=o.object_id
                WHERE o.schema_id=SCHEMA_ID('dbo') AND o.type IN ('P','V','FN','TR') AND o.is_ms_shipped=0 ORDER BY o.name""")
            modules=cursor.fetchall()
            if {row["name"]:row["type"] for row in modules}!=EXPECTED:
                raise ValueError("Unexpected programming object inventory")
            result["objects"]=[{**{key:value for key,value in row.items() if key!="definition"},
                                "installed_definition_sha256":hashlib.sha256(row["definition"].encode()).hexdigest()} for row in modules]
            cursor.execute("SELECT name,is_disabled FROM sys.triggers WHERE is_ms_shipped=0 ORDER BY name")
            result["triggers"]=cursor.fetchall()
            if len(result["triggers"])!=2 or any(row["is_disabled"] for row in result["triggers"]):
                raise ValueError("Both business triggers must remain enabled")
            cursor.execute("SELECT COUNT(*) value FROM sys.indexes WHERE index_id>0 AND object_id IN (SELECT object_id FROM sys.tables)")
            result["base_table_index_count"]=cursor.fetchone()["value"]
            with connection.cursor() as inventory_cursor:
                result["index_inventory"]=validate_inventory(inventory_cursor)
            cursor.execute("SELECT name,is_read_committed_snapshot_on,snapshot_isolation_state_desc FROM sys.databases WHERE name=DB_NAME()")
            result["isolation_configuration"]=cursor.fetchone()
            cursor.execute("""SELECT COUNT_BIG(*) trips,SUM(capacity) capacity,SUM(confirmed_seats) confirmed_seats,
                SUM(available_inventory_seats) available_inventory_seats,SUM(saleable_seats) saleable_seats,
                MIN(confirmed_occupancy_percent) min_occupancy,MAX(confirmed_occupancy_percent) max_occupancy
                FROM dbo.vw_TripAvailability""")
            result["trip_view_dataset_totals"]=cursor.fetchone()
            cursor.execute("""SELECT COUNT_BIG(*) bookings,SUM(successful_charges) charges,SUM(successful_refunds) refunds,
                SUM(net_paid) net_paid,SUM(refundable_balance) refund_balance FROM dbo.vw_BookingPaymentSummary""")
            result["booking_view_dataset_totals"]=cursor.fetchone()
        with connection.cursor() as cursor:
            result["queries"]=[execute_query(cursor,path) for path in QUERIES]
    result["stage"]="test_results"
    save_json(output,result)
    root=ET.parse(tests_xml).getroot()
    cases=[]
    for case in root.iter("testcase"):
        cases.append({"name":case.attrib["name"],"class":case.attrib.get("classname"),
                      "seconds":float(case.attrib.get("time",0)),
                      "passed":all(case.find(tag) is None for tag in ("failure","error","skipped")),
                      "observations":[dict(prop.attrib) for prop in case.iter("property")]})
    result["tests"]={"source":str(tests_xml),"executed_by_this_verifier":False,
                     "suites":[dict(suite.attrib) for suite in root.iter("testsuite")],"cases":cases}
    if not cases or not all(case["passed"] for case in cases):
        raise ValueError("Supplied JUnit results include unsuccessful or skipped tests")
    result["stage"]="full_dataset_preservation"
    save_json(output,result)
    dataset_output=output.with_name(output.stem+"_dataset.json")
    dataset=verify_dataset(dataset_dir,dataset_output)
    result["dataset_preservation"]={"source":str(dataset_output),"status":dataset["status"],
                                    "total_records":dataset["total_records"],"counts":dataset["counts"],
                                    "passed_checks":sum(check["passed"] for check in dataset["checks"].values())}
    result.update(status="passed",stage="complete",seconds=time.perf_counter()-began,
                  limitations=["Payments are simulated SQL operations, not real gateway integrations.",
                               "Procedures join caller transactions; callers must roll back after errors and commit successful outer transactions.",
                               "Direct concurrent payment DML can be a deadlock victim; transaction rollback preserves financial caps. Phase 7 covers formal concurrency/deadlock/recovery experiments.",
                               "No SQL-to-Mongo event publisher is implemented in this phase."])
    save_json(output,result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests-xml",type=Path,required=True,help="JUnit from a just-completed full live pytest run; tests are not rerun")
    parser.add_argument("--dataset-dir",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--output",type=Path,default=Path("evidence/phase5_verification.json"))
    args=parser.parse_args()
    try:
        result=verify(args.output,args.tests_xml,args.dataset_dir)
    except Exception as error:
        failure={"status":"failed","error_type":type(error).__name__,
                 "message":"Verification stopped; partial evidence is retained. Driver error text is withheld."}
        save_json(args.output.with_name(args.output.stem+"_failure.json"),failure)
        print(json.dumps(failure)); raise SystemExit(1) from None
    print(json.dumps({"status":result["status"],"objects":len(result["objects"]),
                      "tests_passed":len(result["tests"]["cases"]),"dataset":result["dataset_preservation"],
                      "seconds":result["seconds"]},indent=2))


if __name__=="__main__":
    main()
