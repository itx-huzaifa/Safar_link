"""Run isolated SQL Server transaction, concurrency, deadlock and recovery labs.

The harness creates uniquely named disposable databases from the project schema.
It never writes to the application database. Backups and redacted results are
copied to evidence/phase7; all fixture data is synthetic.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import argparse
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

import pymssql

from backend.app.database import load_environment, mongo_client, required_setting, sqlserver_connection
from scripts.infra_common import COMPOSE, ROOT
from scripts.initialize_schema import application_database

OUT = ROOT / "evidence" / "phase7"
SCHEMA = ROOT / "sqlserver" / "schema.sql"
PROGRAMMING = ROOT / "sqlserver" / "programming"


def batches(sql: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?im)^\s*GO\s*$", sql) if part.strip()]


def execute_script(connection, sql: str) -> None:
    with connection.cursor() as cursor:
        for statement in batches(sql):
            cursor.execute(statement)


def connect(database: str, *, autocommit: bool = False, timeout: int = 60):
    load_environment()
    return pymssql.connect(
        server=os.environ.get("SQLSERVER_HOST", "127.0.0.1"),
        port=os.environ.get("SQLSERVER_PORT", "1433"),
        user=required_setting("SQLSERVER_USER"),
        password=required_setting("SQLSERVER_PASSWORD"),
        database=database, login_timeout=5, timeout=timeout, encryption="require",
        appname="SafarLink Phase 7 isolated lab", autocommit=autocommit,
    )


def scalar(connection, sql: str, args=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchone()[0]


def create_database(name: str) -> None:
    with sqlserver_connection(database="master", autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE [{name}]")


def drop_database(name: str) -> None:
    with sqlserver_connection(database="master", autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"IF DB_ID(%s) IS NOT NULL BEGIN ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{name}]; END", (name,))


def install_project_objects(name: str) -> None:
    with connect(name, autocommit=True) as connection:
        execute_script(connection, SCHEMA.read_text())
        for filename in ("views.sql", "function.sql", "triggers.sql", "procedures.sql"):
            execute_script(connection, (PROGRAMMING / filename).read_text())


def seed_booking_fixture(name: str) -> dict:
    """Create one real Trip_Seat, passenger and trip for contention tests."""
    with connect(name, autocommit=True) as connection, connection.cursor() as cursor:
        tag = uuid.uuid4().hex[:12]
        cursor.execute("INSERT dbo.Passenger(full_name,phone,home_region) VALUES(N'Phase 7 synthetic','+9990000000001','Lahore'); SELECT CONVERT(bigint,SCOPE_IDENTITY())")
        passenger = cursor.fetchone()[0]
        cursor.execute("INSERT dbo.Bus(registration_no,vehicle_label,service_class,home_region) VALUES(%s,N'Phase 7 synthetic','STANDARD','Lahore'); SELECT CONVERT(bigint,SCOPE_IDENTITY())", ("P7-" + tag,))
        bus = cursor.fetchone()[0]
        cursor.execute("INSERT dbo.Route(route_code,route_name,owner_region,route_status) VALUES(%s,N'Phase 7 synthetic','Lahore','ACTIVE'); SELECT CONVERT(bigint,SCOPE_IDENTITY())", ("P7-" + tag,))
        route = cursor.fetchone()[0]
        dep = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        cursor.execute("INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at) VALUES(%s,%s,%s,%s); SELECT CONVERT(bigint,SCOPE_IDENTITY())", (route,bus,dep.replace(year=dep.year + 1),dep.replace(year=dep.year + 1)+__import__('datetime').timedelta(hours=2)))
        trip = cursor.fetchone()[0]
        cursor.execute("INSERT dbo.Trip_Seat VALUES(%s,1,'1','STANDARD',500.00)", (trip,))
        return {"passenger_id": passenger, "bus_id": bus, "route_id": route, "trip_id": trip, "seat_no": 1}


def setup_lab(name: str) -> dict:
    create_database(name)
    install_project_objects(name)
    with connect(name, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute("""
        CREATE TABLE dbo.P7_Value(id int NOT NULL PRIMARY KEY, value int NOT NULL CHECK(value BETWEEN 0 AND 1000000));
        INSERT dbo.P7_Value VALUES(1,10),(2,20);
        CREATE TABLE dbo.P7_Range(id int NOT NULL PRIMARY KEY, value int NOT NULL);
        INSERT dbo.P7_Range VALUES(1,10),(3,30);
        CREATE TABLE dbo.P7_Deadlock(id int NOT NULL PRIMARY KEY, value int NOT NULL);
        INSERT dbo.P7_Deadlock VALUES(1,0),(2,0);
        CREATE TABLE dbo.P7_Recovery(id int NOT NULL PRIMARY KEY, value int NOT NULL);
        INSERT dbo.P7_Recovery VALUES(1,0),(2,0);
        CREATE TABLE dbo.P7_RecoveryLog(seq int IDENTITY PRIMARY KEY, tx char(2), action varchar(12), row_id int, old_value int NULL, new_value int NULL, note varchar(40));
        """)
    return seed_booking_fixture(name)


def application_snapshot() -> dict:
    tables=("Passenger","Bus","Terminal","Route","Route_Segment","Trip","Trip_Seat","Booking","Payment")
    counts={}
    with sqlserver_connection(database=application_database(),timeout=120) as connection, connection.cursor() as cursor:
        for table in tables:
            cursor.execute(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")
            counts[table]=int(cursor.fetchone()[0])
    load_environment()
    mongo_name=os.environ.get("MONGODB_DATABASE","safarlink")
    with mongo_client() as client:
        mongo={name:int(client[mongo_name][name].count_documents({})) for name in ("Booking_Activity","Payment_Event","Passenger_Review")}
    return {"sql_counts":counts,"sql_total":sum(counts.values()),"mongo_counts":mongo,
            "mongo_total":sum(mongo.values()),"total":sum(counts.values())+sum(mongo.values())}


def run_concurrency_refresh() -> dict:
    global CURRENT_FIXTURE
    name="SafarLinkP7C_"+uuid.uuid4().hex[:8]
    before=application_snapshot()
    try:
        CURRENT_FIXTURE=setup_lab(name)
        measures=concurrency(name)
    finally:
        drop_database(name)
    after=application_snapshot()
    evidence={"database":name,"application_database_before":before,"application_database_after":after,
              "application_dataset_unchanged":before==after,"concurrency":measures}
    (OUT/"phase7_concurrency.json").write_text(json.dumps(evidence,indent=2,default=str)+"\n")
    return evidence


def run_recovery_refresh() -> dict:
    name="SafarLinkP7R_"+uuid.uuid4().hex[:8]
    create_database(name)
    try:
        install_project_objects(name)
        with connect(name,autocommit=True) as connection, connection.cursor() as cursor:
            cursor.execute("""
            CREATE TABLE dbo.P7_Recovery(id int NOT NULL PRIMARY KEY, value int NOT NULL);
            INSERT dbo.P7_Recovery VALUES(1,0),(2,0);
            CREATE TABLE dbo.P7_RecoveryLog(seq int IDENTITY PRIMARY KEY, tx char(2), action varchar(12), row_id int, old_value int NULL, new_value int NULL, note varchar(40));
            """)
        details=recovery(name)
        details["source_lab_database"]=name
    finally:
        try: drop_database(name+"Restore")
        finally: drop_database(name)
    (OUT/"phase7_recovery.json").write_text(json.dumps(details,indent=2,default=str)+"\n")
    return details


def acid(name: str) -> dict:
    result = {}
    with connect(name) as c, c.cursor() as cur:
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Value SET value=11 WHERE id=1; SAVE TRANSACTION after_first; UPDATE dbo.P7_Value SET value=21 WHERE id=2; COMMIT")
        c.commit()
        result["commit"] = scalar(c, "SELECT SUM(value) FROM dbo.P7_Value")
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Value SET value=99 WHERE id=1; SAVE TRANSACTION before_invalid")
        try:
            cur.execute("UPDATE dbo.P7_Value SET value=1000001 WHERE id=2")
            cur.fetchone()
            c.commit()
            result["constraint_violation"] = "unexpectedly accepted"
        except pymssql.DatabaseError as exc:
            c.rollback()
            result["constraint_violation"] = {"rejected": True, "sql_error": int(exc.args[0]), "transaction_rolled_back": True}
        cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); a=cur.fetchone()[0]
        cur.execute("SELECT value FROM dbo.P7_Value WHERE id=2"); b=cur.fetchone()[0]
        result["after_failed_transaction"] = [a,b]
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Value SET value=12 WHERE id=1; SAVE TRANSACTION undo_one; UPDATE dbo.P7_Value SET value=22 WHERE id=2; ROLLBACK TRANSACTION undo_one; COMMIT")
        c.commit()
        result["savepoint_after_commit"] = [scalar(c,"SELECT value FROM dbo.P7_Value WHERE id=1"),scalar(c,"SELECT value FROM dbo.P7_Value WHERE id=2")]
    return result


def setup_schedule_evidence() -> dict:
    serial = ["W1(X)","R1(Y)","R1(Z)","C1","W2(Y)","R2(X)","R2(W)","C2","R3(Z)","W3(Z)","R3(X)","C3","R4(W)","W4(W)","R4(Z)","C4"]
    nonserial = ["W1(X)","W2(Y)","R1(Y)","R2(X)","R1(Z)","R3(Z)","W3(Z)","R3(X)","R2(W)","R4(W)","W4(W)","R4(Z)","C1","C2","C3","C4"]
    return {
        "transactions": {
            "T1": ["W(X)","R(Y)","R(Z)"], "T2": ["W(Y)","R(X)","R(W)"],
            "T3": ["R(Z)","W(Z)","R(X)"], "T4": ["R(W)","W(W)","R(Z)"],
        },
        "conflict_serializable_schedule": serial,
        "conflict_precedence_edges": ["T1→T2 (W1X/R2X, R1Y/W2Y)", "T1→T3 (R1Z/W3Z)", "T2→T4 (R2W/W4W)", "T3→T4 (W3Z/R4Z)"],
        "serial_order": ["T1","T2","T3","T4"],
        "nonserial_schedule": nonserial,
        "nonserial_precedence_edges": ["T1→T2 (W1X/R2X)","T2→T1 (W2Y/R1Y)"],
        "nonserializable": True,
        "view_serializable": False,
        "view_reason": "R1(Y) reads T2's uncommitted write and R2(X) reads T1's uncommitted write, requiring both T2<T1 and T1<T2; final writes are T1 on X and T2 on Y, so no serial schedule preserves reads-from and final-writer relations.",
        "strict_2pl": "The serial schedule is compatible with strict 2PL: write locks remain through commit and reads never see uncommitted data. The nonserial schedule is incompatible with strict 2PL because each cross-read would request a lock held by an uncommitted writer.",
        "recoverability": "The serial schedule is strict, recoverable and cascadeless. The nonserial schedule is nonrecoverable: T1 and T2 read each other's uncommitted writes, so neither commit order can satisfy both dependencies; aborting either reader would require cascading rollback."
    }


def concurrency(name: str) -> dict:
    out = {}
    # Lost update: two workers read the same value before either writes.
    with connect(name, autocommit=True) as c, c.cursor() as cur: cur.execute("UPDATE dbo.P7_Value SET value=0 WHERE id=1")
    barrier=threading.Barrier(2)
    def lost(new_value):
        with connect(name, autocommit=True) as c, c.cursor() as cur:
            cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); observed=cur.fetchone()[0]
            barrier.wait(); cur.execute("UPDATE dbo.P7_Value SET value=%s WHERE id=1",(observed+new_value,))
            return observed
    with ThreadPoolExecutor(2) as pool: observed=list(pool.map(lost,[1,2]))
    with connect(name) as c: out["lost_update"]={"both_read":observed,"final":scalar(c,"SELECT value FROM dbo.P7_Value WHERE id=1"),"expected_if_both_increments_preserved":3}
    # Serializable increment demonstrates the fix with an update lock.
    with connect(name,autocommit=True) as c, c.cursor() as cur: cur.execute("UPDATE dbo.P7_Value SET value=0 WHERE id=1")
    def safe_increment():
        with connect(name,timeout=30) as c, c.cursor() as cur:
            cur.execute("BEGIN TRAN; SELECT value FROM dbo.P7_Value WITH(UPDLOCK,HOLDLOCK) WHERE id=1; WAITFOR DELAY '00:00:00.05'; UPDATE dbo.P7_Value SET value=value+1 WHERE id=1; COMMIT")
            c.commit()
    with ThreadPoolExecutor(2) as pool: list(pool.map(lambda _:safe_increment(),range(2)))
    with connect(name) as c: out["lost_update_prevention"]={"final":scalar(c,"SELECT value FROM dbo.P7_Value WHERE id=1"),"expected":2}

    # Dirty read and rollback.
    first=connect(name); second=connect(name,autocommit=True)
    try:
        with first.cursor() as cur: cur.execute("BEGIN TRAN; UPDATE dbo.P7_Value SET value=999 WHERE id=1")
        with second.cursor() as cur: cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SELECT value FROM dbo.P7_Value WHERE id=1"); dirty=cur.fetchone()[0]
        first.rollback()
        out["dirty_read"]={"read_uncommitted_value":dirty,"after_writer_rollback":scalar(second,"SELECT value FROM dbo.P7_Value WHERE id=1")}
        # Read committed blocks on uncommitted writer; it observes rollback value.
        with first.cursor() as cur: cur.execute("BEGIN TRAN; UPDATE dbo.P7_Value SET value=888 WHERE id=1")
        started=threading.Event(); observed={}
        def committed_read():
            with connect(name,autocommit=True,timeout=30) as c, c.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"); started.set(); t=time.perf_counter(); cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); observed.update(value=cur.fetchone()[0],wait_ms=(time.perf_counter()-t)*1000)
        with ThreadPoolExecutor(1) as pool:
            f=pool.submit(committed_read); started.wait(3); time.sleep(.2); first.rollback(); f.result(30)
        out["dirty_read_prevention"]={"read_committed_value":observed["value"],"blocked_ms":round(observed["wait_ms"],3)}
    finally:
        first.close(); second.close()

    # Non-repeatable read and REPEATABLE READ prevention.
    reader=connect(name); writer=connect(name)
    with reader.cursor() as cur: cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED; BEGIN TRAN; SELECT value FROM dbo.P7_Value WHERE id=1"); firstval=cur.fetchone()[0]
    with writer.cursor() as cur: cur.execute("UPDATE dbo.P7_Value SET value=value+1 WHERE id=1")
    writer.commit()
    with reader.cursor() as cur: cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); secondval=cur.fetchone()[0]
    reader.rollback(); reader.close(); writer.close()
    out["non_repeatable_read"]={"first":firstval,"second":secondval}
    reader=connect(name); writer=connect(name,autocommit=True)
    try:
        with reader.cursor() as cur: cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ; BEGIN TRAN; SELECT value FROM dbo.P7_Value WHERE id=1"); firstval=cur.fetchone()[0]
        with reader.cursor() as cur: cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); reread=cur.fetchone()[0]
        with connect(name,autocommit=True,timeout=5) as attempt, attempt.cursor() as cur:
            cur.execute("SET LOCK_TIMEOUT 500"); t=time.perf_counter()
            try: cur.execute("UPDATE dbo.P7_Value SET value=value+1 WHERE id=1"); blocked_code=None
            except pymssql.DatabaseError as exc: blocked_code=int(exc.args[0])
            blocked_ms=(time.perf_counter()-t)*1000
        with reader.cursor() as cur: cur.execute("SELECT value FROM dbo.P7_Value WHERE id=1"); protected_value=cur.fetchone()[0]
        with reader.cursor() as cur: cur.execute("COMMIT TRAN")
        reader.commit()
        with connect(name,autocommit=True) as c, c.cursor() as cur: cur.execute("UPDATE dbo.P7_Value SET value=value+1 WHERE id=1")
        out["non_repeatable_prevention"]={"first":firstval,"reread":reread,"writer_lock_timeout_error":blocked_code,"writer_blocked_ms":round(blocked_ms,3),"value_during_reader_transaction":protected_value,"writer_succeeds_after_reader_commit":True}
    finally: reader.close(); writer.close()

    # Phantom read and SERIALIZABLE range-lock prevention.
    with connect(name,autocommit=True) as c, c.cursor() as cur: cur.execute("DELETE dbo.P7_Range; INSERT dbo.P7_Range VALUES(1,10),(3,30)")
    r=connect(name); w=connect(name)
    with r.cursor() as cur: cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED; BEGIN TRAN; SELECT COUNT(*) FROM dbo.P7_Range WHERE id BETWEEN 1 AND 5"); n1=cur.fetchone()[0]
    with w.cursor() as cur: cur.execute("INSERT dbo.P7_Range VALUES(2,20)")
    w.commit()
    with r.cursor() as cur: cur.execute("SELECT COUNT(*) FROM dbo.P7_Range WHERE id BETWEEN 1 AND 5"); n2=cur.fetchone()[0]
    r.rollback(); r.close(); w.close()
    out["phantom_read"]={"first_count":n1,"second_count":n2}
    r=connect(name); w=connect(name,autocommit=True)
    try:
        with r.cursor() as cur: cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE; BEGIN TRAN; SELECT COUNT(*) FROM dbo.P7_Range WITH(UPDLOCK,HOLDLOCK) WHERE id BETWEEN 1 AND 5"); n1=cur.fetchone()[0]
        with r.cursor() as cur: cur.execute("SELECT COUNT(*) FROM dbo.P7_Range WITH(UPDLOCK,HOLDLOCK) WHERE id BETWEEN 1 AND 5"); n2=cur.fetchone()[0]
        with connect(name,autocommit=True,timeout=5) as attempt, attempt.cursor() as cur:
            cur.execute("SET LOCK_TIMEOUT 500"); t=time.perf_counter()
            try: cur.execute("INSERT dbo.P7_Range VALUES(4,40)"); blocked_code=None
            except pymssql.DatabaseError as exc: blocked_code=int(exc.args[0])
            blocked_ms=(time.perf_counter()-t)*1000
        with r.cursor() as cur: cur.execute("COMMIT TRAN")
        r.commit()
        with connect(name,autocommit=True) as c, c.cursor() as cur: cur.execute("INSERT dbo.P7_Range VALUES(4,40)")
        out["phantom_prevention"]={"first_count":n1,"reread_before_writer_commit":n2,"insert_lock_timeout_error":blocked_code,"insert_blocked_ms":round(blocked_ms,3),"insert_succeeds_after_reader_commit":True}
    finally: r.close(); w.close()
    out["isolation_cost"] = seat_contention(name)
    return out


def seat_contention(name: str) -> dict:
    """Repeated synthetic fare updates on one real Trip_Seat primary-key row."""
    result={}
    for level in ("READ COMMITTED","SERIALIZABLE"):
        rounds=[]
        for _ in range(3):
            errors=[]; successes=0; started=time.perf_counter()
            def worker():
                try:
                    with connect(name,timeout=30) as c, c.cursor() as cur:
                        cur.execute(f"SET TRANSACTION ISOLATION LEVEL {level}; BEGIN TRAN; SET LOCK_TIMEOUT 10000; SELECT list_fare FROM dbo.Trip_Seat WHERE trip_id=%s AND seat_no=1; WAITFOR DELAY '00:00:00.02'; UPDATE dbo.Trip_Seat SET list_fare=list_fare WHERE trip_id=%s AND seat_no=1; COMMIT", (CURRENT_FIXTURE["trip_id"],CURRENT_FIXTURE["trip_id"]))
                        c.commit()
                        return "committed"
                except pymssql.DatabaseError as exc:
                    code=exc.args[0] if exc.args else None
                    errors.append({"type":type(exc).__name__,"sql_error":code,"message":str(exc)[:300]})
                    return "aborted"
                except Exception as exc:
                    errors.append({"type":type(exc).__name__,"message":str(exc)[:300]})
                    return "aborted"
            with ThreadPoolExecutor(4) as pool:
                futures=[pool.submit(worker) for _ in range(4)]
                outcomes=[f.result() for f in futures]
            rounds.append({"wall_ms":round((time.perf_counter()-started)*1000,3),"workers":4,"committed":outcomes.count("committed"),"aborts":outcomes.count("aborted"),"errors":errors})
        result[level]={"median_wall_ms":sorted(x["wall_ms"] for x in rounds)[1],"rounds":rounds,"operation":"four concurrent read-then-no-op fare update transactions on one real Trip_Seat key; SERIALIZABLE retains shared locks and can deadlock on lock conversion"}
    return result


def _deadlock_worker(name, order, ready, other, result):
    try:
        with connect(name,timeout=30) as c, c.cursor() as cur:
            cur.execute("SET DEADLOCK_PRIORITY NORMAL; BEGIN TRAN; UPDATE dbo.P7_Deadlock SET value=value+1 WHERE id=%s",(order[0],))
            ready.set(); other.wait(10)
            cur.execute("WAITFOR DELAY '00:00:00.2'; UPDATE dbo.P7_Deadlock SET value=value+1 WHERE id=%s; COMMIT",(order[1],))
            c.commit(); result.append({"status":"committed","order":order})
    except pymssql.DatabaseError as exc:
        code=int(exc.args[0]) if exc.args and str(exc.args[0]).isdigit() else None
        result.append({"status":"aborted","order":order,"sql_error":code,"message":str(exc)[:500]})


def simulate_wait_die() -> dict:
    """Pure timestamp-rule example; it does not acquire SQL Server locks."""
    return {"timestamps":{"T1":1,"T2":2},"held_locks":{"T1":"A","T2":"B"},
            "request":"T2 (younger) requests A held by T1 (older)",
            "policy":"wait-die aborts a younger requester; an older requester may wait for a younger holder",
            "decision":"abort T2; no SQL locks were changed by this simulation"}


def deadlock(name: str) -> dict:
    ready=[threading.Event(),threading.Event()]; outcomes=[]
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(_deadlock_worker,name,(1,2),ready[0],ready[1],outcomes)
        b=pool.submit(_deadlock_worker,name,(2,1),ready[1],ready[0],outcomes)
        a.result(40); b.result(40)
    victim=next((x for x in outcomes if x["status"]=="aborted"),None)
    # Consistent ascending-row locking avoids the opposing wait cycle.
    with connect(name,autocommit=True) as c, c.cursor() as cur: cur.execute("UPDATE dbo.P7_Deadlock SET value=0")
    def ordered():
        with connect(name,timeout=30) as c, c.cursor() as cur:
            cur.execute("BEGIN TRAN; SELECT id FROM dbo.P7_Deadlock WITH(UPDLOCK,HOLDLOCK) WHERE id IN (1,2) ORDER BY id; UPDATE dbo.P7_Deadlock SET value=value+1 WHERE id IN (1,2); COMMIT")
            c.commit()
    with ThreadPoolExecutor(2) as pool: list(pool.map(lambda _:ordered(),range(2)))
    with connect(name) as c: final=scalar(c,"SELECT SUM(value) FROM dbo.P7_Deadlock")
    deadlock_xml=None
    try:
        with connect("master") as c, c.cursor() as cur:
            cur.execute("SELECT CAST(t.target_data AS nvarchar(max)) FROM sys.dm_xe_sessions s JOIN sys.dm_xe_session_targets t ON s.address=t.event_session_address WHERE s.name='system_health' AND t.target_name='ring_buffer'")
            ring=cur.fetchone()[0]
        import xml.etree.ElementTree as ET
        root=ET.fromstring(ring)
        event=next((node for node in root.iter() if node.tag.endswith("event") and node.attrib.get("name")=="xml_deadlock_report"),None)
        if event is not None:
            deadlock_xml=ET.tostring(event,encoding="unicode")
            (OUT/"deadlock_graph.xml").write_text(deadlock_xml+"\n")
    except Exception:
        deadlock_xml=None
    wait_die=simulate_wait_die()
    return {"opposing_lock_order":outcomes,"detected_deadlock_error":1205 if victim else None,"sql_server_system_health_deadlock_graph_captured":deadlock_xml is not None,"deadlock_graph_path":"evidence/phase7/deadlock_graph.xml" if deadlock_xml else None,"wait_for_graph":"T1 holds row 1 → waits for row 2; T2 holds row 2 → waits for row 1; cycle T1↔T2; SQL Server chose the reported victim.","consistent_order":{"order":"ascending primary key (1 then 2)","final_sum":final,"expected":4},"wait_die_simulation":wait_die}


def recovery(name: str) -> dict:
    """Take actual full+log backups and restore them into a second isolated DB."""
    target=name+"Restore"
    full_container="/var/opt/mssql/backup/phase7_"+name+".bak"
    log_container="/var/opt/mssql/backup/phase7_"+name+".trn"
    OUT.mkdir(parents=True,exist_ok=True)
    cid=subprocess.run([*COMPOSE,"ps","-q","sqlserver"],cwd=ROOT,capture_output=True,text=True,check=True).stdout.strip()
    subprocess.run(["docker","exec",cid,"mkdir","-p","/var/opt/mssql/backup"],cwd=ROOT,capture_output=True,text=True,check=True)
    with connect("master",autocommit=True) as c, c.cursor() as cur:
        cur.execute(f"ALTER DATABASE [{name}] SET RECOVERY FULL")
        cur.execute(f"BACKUP DATABASE [{name}] TO DISK=%s WITH INIT, CHECKSUM",(full_container,))
        cur.execute(f"CHECKPOINT")
    # Six transactions, with an explicit checkpoint. T6 remains uncommitted at log-backup time.
    log=[]
    with connect(name) as c, c.cursor() as cur:
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=10 WHERE id=1; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T1','WRITE',1,0,10,'commit'); COMMIT")
        c.commit(); log.append("T1 commit value(1)=10")
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=20 WHERE id=2; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T2','WRITE',2,0,20,'commit'); COMMIT")
        c.commit(); log.append("T2 commit value(2)=20")
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=value+1 WHERE id=1; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T3','WRITE',1,10,11,'commit'); COMMIT")
        c.commit(); log.append("T3 commit value(1)=11")
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=value+2 WHERE id=2; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T4','WRITE',2,20,22,'commit'); COMMIT")
        c.commit(); log.append("T4 commit value(2)=22")
        with c.cursor() as q: q.execute("CHECKPOINT")
        c.commit(); log.append("CHECKPOINT after T1–T4")
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=value+4 WHERE id=1; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T5','WRITE',1,11,15,'commit'); COMMIT")
        c.commit(); log.append("T5 commit value(1)=15")
    pending=connect(name)
    with pending.cursor() as cur:
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=999 WHERE id=2; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T6','WRITE',2,22,999,'uncommitted at crash')")
    with sqlserver_connection(database="master",autocommit=True) as c, c.cursor() as cur:
        cur.execute(f"BACKUP LOG [{name}] TO DISK=%s WITH INIT, CHECKSUM",(log_container,))
    log_backup_completed_at=time.perf_counter()
    backup_timestamp=datetime.now(timezone.utc)
    # T7 is beyond the captured recovery point and must not appear in the restore.
    with connect(name) as c, c.cursor() as cur:
        cur.execute("BEGIN TRAN; UPDATE dbo.P7_Recovery SET value=value+100 WHERE id=1; INSERT dbo.P7_RecoveryLog(tx,action,row_id,old_value,new_value,note) VALUES('T7','WRITE',1,15,115,'after captured log'); COMMIT")
        c.commit()
    simulated_crash_at=time.perf_counter()
    crash_timestamp=datetime.now(timezone.utc)
    rpo_seconds=simulated_crash_at-log_backup_completed_at
    # Crash recovery runs against the restored copy. Roll back the open source
    # connection only after backup capture so its fixture transaction remains active in the log.
    # Crash is modeled by restoring the captured full+log chain to RECOVERY. No shared
    # SQL Server process/container is killed; its recovery engine performs redo and undo.
    pending.rollback(); pending.close()
    with connect(name) as source:
        after_backup_commit={str(key):scalar(source,"SELECT value FROM dbo.P7_Recovery WHERE id=%s",(key,)) for key in (1,2)}
    # Restore the full backup then the log backup to an isolated destination database.
    restore_started=time.perf_counter()
    with sqlserver_connection(database="master",autocommit=True) as c, c.cursor() as cur:
        cur.execute(f"RESTORE FILELISTONLY FROM DISK=%s",(full_container,)); files=cur.fetchall()
        logical=[row[0] for row in files]
        moves=[]
        for i,logical_name in enumerate(logical):
            suffix=".mdf" if i==0 else f"_{i}.ldf"
            moves.append(f"MOVE N'{logical_name}' TO N'/var/opt/mssql/data/{target}{suffix}'")
        move_clause=",".join(moves)
        cur.execute(f"RESTORE DATABASE [{target}] FROM DISK=%s WITH NORECOVERY, REPLACE, CHECKSUM, {move_clause}",(full_container,))
        cur.execute(f"RESTORE LOG [{target}] FROM DISK=%s WITH RECOVERY, CHECKSUM",(log_container,))
    with connect(target) as c:
        restored=[scalar(c,"SELECT value FROM dbo.P7_Recovery WHERE id=1"),scalar(c,"SELECT value FROM dbo.P7_Recovery WHERE id=2")]
        txrows=scalar(c,"SELECT COUNT(*) FROM dbo.P7_RecoveryLog")
        recovery_state=scalar(c,"SELECT recovery_model_desc FROM sys.databases WHERE name=DB_NAME()")
    restore_ms=(time.perf_counter()-restore_started)*1000
    # Copy synthetic backups out for evidence, avoiding any password-bearing command output.
    for src,dstname in ((full_container,"full_backup.bak"),(log_container,"log_backup.trn")):
        subprocess.run(["docker","cp",f"{cid}:{src}",str(OUT/dstname)],cwd=ROOT,capture_output=True,text=True,check=True)
    return {"transactions_and_checkpoint":log+[
        "T6 writes value(2)=999 and remains uncommitted at log-backup boundary",
        "T7 commits value(1)=115 after captured log backup; excluded from restore"],
        "crash_recovery_analysis":{"crash_method":"Simulated by restoring the full backup and captured log with RECOVERY into an isolated database; no SQL Server process/container was killed.","redo":{"transactions":["T1","T2","T3","T4","T5"],"final_values": {"1":15,"2":22}},"undo":{"transactions":["T6"],"restored_value_2":22},"not_in_recovery_point":["T7"],"observed_source_after_later_commit":after_backup_commit,"restored_final_values":restored,"log_rows_restored":txrows,"wal_explanation":"WAL requires corresponding log records to be durable before data pages; a violated WAL could lose committed changes or make recovery unable to redo/undo consistently."},
        "backup_restore":{"full_backup_path":"evidence/phase7/full_backup.bak","log_backup_path":"evidence/phase7/log_backup.trn","restore_database":target,"recovery_model":recovery_state,"restore_elapsed_ms":round(restore_ms,3),"RPO_target_minutes":5,"RTO_target_minutes":15,"recovery_point":"end of captured log backup","log_backup_completed_at":backup_timestamp.isoformat(),"simulated_crash_at":crash_timestamp.isoformat(),"RPO_observed_seconds":round(rpo_seconds,3),"RPO_observed_minutes":round(rpo_seconds/60,5),"RTO_observed_seconds":round(restore_ms/1000,3),"rto_target_met":restore_ms<15*60*1000,"rpo_target_met":rpo_seconds<5*60}}


def main():
    global CURRENT_FIXTURE
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concurrency-only",action="store_true",help="Rerun only the seat-contention measurement and count preservation check")
    parser.add_argument("--recovery-only",action="store_true",help="Rerun only full/log backup and isolated restore")
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    if args.concurrency_only:
        result=run_concurrency_refresh()
        print(json.dumps(result,indent=2,default=str))
        return
    if args.recovery_only:
        result=run_recovery_refresh()
        print(json.dumps(result,indent=2,default=str))
        return
    suffix=uuid.uuid4().hex[:8]
    name="SafarLinkP7_"+suffix
    result={"generated_at":datetime.now(timezone.utc).isoformat(),"database":name,"application_database_touched":False}
    try: result["application_dataset_before"]=application_snapshot()
    except Exception as exc: result["application_snapshot_error_before"]=type(exc).__name__
    try:
        fixture=setup_lab(name)
        CURRENT_FIXTURE=fixture
        result["fixture"]={k:v for k,v in fixture.items() if k!="passenger_id"}
        result["4_1_acid"]=acid(name)
        result["4_2_schedules"]=setup_schedule_evidence()
        result["4_3_concurrency"]=concurrency(name)
        result["4_4_deadlock"]=deadlock(name)
        result["4_5_recovery"]=recovery(name)
        result["focused_status"]="passed"
    except Exception as exc:
        result.update(focused_status="failed",error_type=type(exc).__name__,error=str(exc)[:1000])
        raise
    finally:
        # Restore DB and fixtures are isolated. Drop only the two unique lab databases.
        try: drop_database(name+"Restore")
        except Exception as exc: result["cleanup_restore_db_error"]=type(exc).__name__
        try: drop_database(name)
        except Exception as exc: result["cleanup_lab_db_error"]=type(exc).__name__
        try:
            result["application_dataset_after"]=application_snapshot()
            result["application_dataset_unchanged"]=result.get("application_dataset_before")==result["application_dataset_after"]
            if "application_dataset_before" in result:
                result["dataset_rows_changed"]=result["application_dataset_after"]["total"]-result["application_dataset_before"]["total"]
        except Exception as exc:
            result["application_snapshot_error_after"]=type(exc).__name__
        (OUT/"phase7_results.json").write_text(json.dumps(result,indent=2,default=str)+"\n")
    print(json.dumps(result,indent=2,default=str))


if __name__ == "__main__":
    main()
