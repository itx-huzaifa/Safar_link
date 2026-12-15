"""Live Phase 5 cases: each test owns a new route/trip and deletes only its fixtures."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from threading import Barrier
from uuid import uuid4

import pymssql
import pytest

from backend.app.database import sqlserver_connection
from scripts.initialize_programming import EXPECTED, initialize
from scripts.initialize_schema import application_database
from scripts.run_relational_queries import HEADER, QUERIES, execute_query
from query_optimization.indexes import validate_inventory

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("SAFARLINK_INTEGRATION") != "1", reason="Enable against the initialized Phase 5 lab")]


def rows(connection, statement, values=()):
    with connection.cursor(as_dict=True) as cursor:
        cursor.execute(statement, values)
        return cursor.fetchall() if cursor.description else []


def scalar(connection, statement, values=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, values)
        return cursor.fetchone()[0]


def new_id(connection, statement, values=()):
    return scalar(connection, statement + "; SELECT CONVERT(bigint,SCOPE_IDENTITY()) id", values)


def note(record_property, label, value):
    record_property(label, json.dumps(value, default=str, sort_keys=True))


def rejected(connection, statement, values, code, record_property):
    with pytest.raises(pymssql.DatabaseError) as error:
        rows(connection, statement, values)
    assert error.value.args[0] == code
    note(record_property, "rejected_sql_error", code)


@pytest.fixture
def lab():
    with sqlserver_connection(database=application_database(), autocommit=True, timeout=30) as connection:
        token = "P5-" + uuid4().hex[:16]
        passengers = [new_id(connection, """INSERT dbo.Passenger(full_name,phone,home_region)
                     VALUES(N'Phase 5 synthetic passenger','+9990000000001','Lahore')""") for _ in range(2)]
        bus = new_id(connection, "INSERT dbo.Bus(registration_no,vehicle_label,service_class,home_region) VALUES(%s,N'Phase 5 fixture','STANDARD','Lahore')", (token,))
        route = new_id(connection, "INSERT dbo.Route(route_code,route_name,owner_region,route_status) VALUES(%s,N'Phase 5 fixture','Lahore','ACTIVE')", (token,))
        departure = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) + timedelta(days=3)
        trip = new_id(connection, "INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at) VALUES(%s,%s,%s,%s)", (route,bus,departure,departure+timedelta(hours=2)))
        for seat in (1,2,3):
            rows(connection, "INSERT dbo.Trip_Seat VALUES(%s,%s,%s,'STANDARD',500)", (trip,seat,str(seat)))
        seed = dict(connection=connection, passengers=passengers, bus=bus, route=route, trip=trip, departure=departure)
        try:
            yield seed
        finally:
            connection.rollback()
            # Cancel confirmed fixture allocations before removing their funds.
            # Trigger checks remain enabled throughout cleanup.
            rows(connection, """DECLARE @cancel datetime2(3)=SYSUTCDATETIME();
                UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=@cancel,released_at=@cancel
                WHERE trip_id=%s AND booking_status='CONFIRMED'""", (trip,))
            rows(connection, "DELETE dbo.Payment WHERE booking_id IN (SELECT booking_id FROM dbo.Booking WHERE trip_id=%s)", (trip,))
            rows(connection, "DELETE dbo.Booking WHERE trip_id=%s", (trip,))
            rows(connection, "DELETE dbo.Trip_Seat WHERE trip_id=%s", (trip,))
            rows(connection, "DELETE dbo.Trip WHERE trip_id=%s", (trip,))
            rows(connection, "DELETE dbo.Route WHERE route_id=%s", (route,))
            rows(connection, "DELETE dbo.Bus WHERE bus_id=%s", (bus,))
            for passenger in passengers:
                rows(connection, "DELETE dbo.Passenger WHERE passenger_id=%s", (passenger,))


def hold(lab, seat=1, passenger=None, connection=None):
    return rows(connection or lab["connection"], "EXEC dbo.usp_HoldSeat @passenger_id=%s,@trip_id=%s,@seat_no=%s",
                (passenger or lab["passengers"][0],lab["trip"],seat))[0]


def confirm(lab, booking, event=None, amount=Decimal("500.00"), success=True, connection=None):
    return rows(connection or lab["connection"], "EXEC dbo.usp_ConfirmBooking @booking_id=%s,@gateway_provider='PHASE5_SIMULATED',@gateway_event_id=%s,@amount=%s,@simulate_success=%s",
                (booking,event or uuid4().hex,amount,success))[0]


def cancel(lab, booking, when=None):
    when = when or datetime.now(timezone.utc).replace(tzinfo=None)
    rows(lab["connection"], "UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=%s,released_at=%s WHERE booking_id=%s", (when,when,booking))


def payment(lab, booking, kind="CHARGE", amount=500, status="SUCCEEDED", event=None):
    return new_id(lab["connection"], """INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,created_at,settled_at)
        VALUES(%s,%s,%s,'PHASE5_DIRECT',%s,%s,SYSUTCDATETIME(),CASE WHEN %s='PENDING' THEN NULL ELSE SYSUTCDATETIME() END)""",
        (booking,kind,amount,event or uuid4().hex,status,status))


def old_hold(lab):
    created = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    booking = new_id(lab["connection"], """INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare,created_at,hold_expires_at)
        VALUES(%s,%s,1,500,%s,%s)""", (lab["passengers"][0],lab["trip"],created,created+timedelta(minutes=15)))
    return booking


def test_catalog_and_repeatable_programming_installation(record_property):
    assert initialize()["objects"] == EXPECTED
    with sqlserver_connection(database=application_database()) as connection:
        assert scalar(connection,"SELECT COUNT(*) FROM sys.triggers WHERE is_disabled=0 AND name IN ('tr_Booking_StatusGuard','tr_Payment_FinancialGuard')") == 2
        with connection.cursor() as cursor:
            inventory=validate_inventory(cursor)
        assert inventory["correctness"]==18
        assert inventory["total"]==18+inventory["retained_performance"]
    note(record_property,"objects",EXPECTED)


def test_hold_success_and_availability(lab,record_property):
    booking=hold(lab)
    assert booking["booking_status"]=="HELD" and booking["quoted_fare"]==Decimal("500.00")
    assert timedelta(minutes=14)<booking["hold_expires_at"]-booking["created_at"]<=timedelta(minutes=15)
    view=rows(lab["connection"],"SELECT * FROM dbo.vw_TripAvailability WHERE trip_id=%s",(lab["trip"],))[0]
    assert (view["capacity"],view["held_seats"],view["saleable_seats"],view["confirmed_occupancy_percent"])==(3,1,2,Decimal("0.00"))
    note(record_property,"hold",booking); note(record_property,"view",view)


@pytest.mark.parametrize("case,code",[("passenger",51011),("seat",51012),("duration",51010),("occupied",51015),("closed_trip",51013),("bus",51013),("route",51013),("zero_fare",51014)])
def test_hold_rejections(lab,case,code,record_property):
    c=lab["connection"]; passenger=lab["passengers"][0]; seat=1; minutes=15
    if case=="passenger": passenger=-1
    if case=="seat": seat=80
    if case=="duration": minutes=0
    if case=="occupied": hold(lab)
    if case=="closed_trip": rows(c,"UPDATE dbo.Trip SET trip_status='CANCELLED' WHERE trip_id=%s",(lab["trip"],))
    if case=="bus": rows(c,"UPDATE dbo.Bus SET operational_status='MAINTENANCE' WHERE bus_id=%s",(lab["bus"],))
    if case=="route": rows(c,"UPDATE dbo.Route SET route_status='RETIRED' WHERE route_id=%s",(lab["route"],))
    if case=="zero_fare": rows(c,"UPDATE dbo.Trip_Seat SET list_fare=0 WHERE trip_id=%s",(lab["trip"],))
    rejected(c,"EXEC dbo.usp_HoldSeat %s,%s,%s,%s",(passenger,lab["trip"],seat,minutes),code,record_property)
    assert scalar(c,"SELECT @@TRANCOUNT")==0


def test_stale_hold_reclaimed_without_overlapping_history(lab,record_property):
    old=old_hold(lab); new=hold(lab)
    history=rows(lab["connection"],"SELECT booking_id,booking_status,created_at,released_at FROM dbo.Booking WHERE trip_id=%s ORDER BY booking_id",(lab["trip"],))
    assert history[0]["booking_status"]=="EXPIRED" and history[1]["booking_status"]=="HELD"
    assert history[0]["released_at"]<=history[1]["created_at"] and old!=new["booking_id"]
    note(record_property,"history",history)


def test_funded_stale_hold_is_not_silently_expired(lab,record_property):
    old=old_hold(lab); payment(lab,old)
    rejected(lab["connection"],"EXEC dbo.usp_HoldSeat %s,%s,1",(lab["passengers"][1],lab["trip"]),51044,record_property)
    assert scalar(lab["connection"],"SELECT booking_status FROM dbo.Booking WHERE booking_id=%s",(old,))=="HELD"


def test_confirmation_atomic_success_retry_and_retry_after_cancellation(lab,record_property):
    booking=hold(lab)["booking_id"]; event=uuid4().hex
    first=confirm(lab,booking,event); retry=confirm(lab,booking,event)
    assert not first["already_processed"] and retry["already_processed"] and first["payment_id"]==retry["payment_id"]
    summary=rows(lab["connection"],"SELECT booking_status,net_paid,payment_summary FROM dbo.vw_BookingPaymentSummary WHERE booking_id=%s",(booking,))[0]
    assert summary==dict(booking_status="CONFIRMED",net_paid=Decimal("500.00"),payment_summary="PAID")
    cancel(lab,booking); late_retry=confirm(lab,booking,event)
    assert late_retry["booking_status"]=="CANCELLED" and late_retry["payment_id"]==first["payment_id"]
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Payment WHERE booking_id=%s",(booking,))==1
    note(record_property,"first",first); note(record_property,"retry",retry); note(record_property,"cancelled_retry",late_retry)


@pytest.mark.parametrize("case,code",[("amount",51026),("expired",51025),("missing",51021),("cancelled",51024),("simulation",51028),("blank",51020),("long_provider",51020),("long_event",51020),("padded",51020),("closed_trip",51027)])
def test_confirmation_rejections_and_rollback(lab,case,code,record_property):
    c=lab["connection"]; booking=old_hold(lab) if case=="expired" else hold(lab)["booking_id"]
    target=booking; amount=500; success=True; provider="PHASE5_SIMULATED"; event=uuid4().hex
    if case=="amount": amount=499
    if case=="missing": target=-1
    if case=="cancelled": cancel(lab,booking)
    if case=="simulation": success=False
    if case=="blank": event=""
    if case=="padded": event=" padded "
    if case=="long_provider": provider="x"*33
    if case=="long_event": event="x"*129
    if case=="closed_trip": rows(c,"UPDATE dbo.Trip SET trip_status='CANCELLED' WHERE trip_id=%s",(lab["trip"],))
    rejected(c,"EXEC dbo.usp_ConfirmBooking %s,%s,%s,%s,%s",(target,provider,event,amount,success),code,record_property)
    assert scalar(c,"SELECT COUNT(*) FROM dbo.Payment WHERE booking_id=%s",(booking,))==0
    assert scalar(c,"SELECT @@TRANCOUNT")==0
    state=scalar(c,"SELECT booking_status FROM dbo.Booking WHERE booking_id=%s",(booking,))
    assert state==("CANCELLED" if case=="cancelled" else "HELD")
    note(record_property,"post_failure_state",state)


def test_gateway_event_payload_conflicts_are_rejected(lab,record_property):
    first=hold(lab)["booking_id"]; second=hold(lab,2)["booking_id"]; event=uuid4().hex
    confirm(lab,first,event)
    for booking,amount in ((second,500),(first,499)):
        rejected(lab["connection"],"EXEC dbo.usp_ConfirmBooking %s,'PHASE5_SIMULATED',%s,%s",(booking,event,amount),51023,record_property)
    rejected(lab["connection"],"EXEC dbo.usp_ConfirmBooking %s,'PHASE5_SIMULATED',%s,500",(first,uuid4().hex),51024,record_property)


def test_procedures_do_not_commit_callers_transaction(lab,record_property):
    with sqlserver_connection(database=application_database()) as connection:
        booking=hold(lab,connection=connection)["booking_id"]
        result=confirm(lab,booking,connection=connection)
        assert scalar(connection,"SELECT @@TRANCOUNT")==1
        connection.rollback()
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Booking WHERE booking_id=%s",(booking,))==0
    note(record_property,"rolled_back_success",result)


def test_nested_failure_requires_caller_rollback(lab,record_property):
    with sqlserver_connection(database=application_database()) as connection:
        booking=hold(lab,connection=connection)["booking_id"]
        rejected(connection,"EXEC dbo.usp_ConfirmBooking %s,'PHASE5_SIMULATED',%s,500,0",(booking,uuid4().hex),51028,record_property)
        state=scalar(connection,"SELECT XACT_STATE()")
        # THROW/XACT_ABORT may leave an uncommittable caller transaction or
        # SQL Server may already roll it back at the client batch boundary.
        assert state in (-1,0)
        note(record_property,"caller_transaction_state_after_error",state)
        connection.rollback()
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Booking WHERE booking_id=%s",(booking,))==0


def test_booking_trigger_valid_multirow_and_invalid_batch_rollback(lab,record_property):
    a=hold(lab)["booking_id"]; b=hold(lab,2)["booking_id"]
    cancel(lab,a)
    rejected(lab["connection"],"""UPDATE dbo.Booking SET booking_status='HELD',cancelled_at=NULL,released_at=NULL
        WHERE booking_id IN (%s,%s)""",(a,b),51041,record_property)
    assert rows(lab["connection"],"SELECT booking_status FROM dbo.Booking WHERE booking_id IN (%s,%s) ORDER BY booking_id",(a,b))==[{"booking_status":"CANCELLED"},{"booking_status":"HELD"}]
    rows(lab["connection"],"DECLARE @cancel datetime2(3)=SYSUTCDATETIME(); UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=@cancel,released_at=@cancel WHERE booking_id IN (%s,%s)",(b,hold(lab,3)["booking_id"]))
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Booking WHERE trip_id=%s AND booking_status='CANCELLED'",(lab["trip"],))==3


def test_multirow_confirmation_needs_every_booking_funded(lab,record_property):
    a=hold(lab)["booking_id"]; b=hold(lab,2)["booking_id"]; payment(lab,a)
    sql="UPDATE dbo.Booking SET booking_status='CONFIRMED',confirmed_at=SYSUTCDATETIME() WHERE booking_id IN (%s,%s)"
    rejected(lab["connection"],sql,(a,b),51044,record_property)
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Booking WHERE trip_id=%s AND booking_status='HELD'",(lab["trip"],))==2
    payment(lab,b); rows(lab["connection"],sql,(a,b))
    note(record_property,"confirmed_bookings",rows(lab["connection"],"SELECT booking_id,booking_status FROM dbo.Booking WHERE trip_id=%s",(lab["trip"],)))


@pytest.mark.parametrize("mutation",["quoted_fare=501","seat_no=3","hold_expires_at=DATEADD(minute,1,hold_expires_at)"])
def test_booking_contract_is_immutable(lab,mutation,record_property):
    booking=hold(lab)["booking_id"]
    rejected(lab["connection"],f"UPDATE dbo.Booking SET {mutation} WHERE booking_id=%s",(booking,),51042,record_property)


def test_direct_final_state_insert_is_rejected(lab,record_property):
    rejected(lab["connection"],"""INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare,booking_status,created_at,hold_expires_at,released_at)
        VALUES(%s,%s,1,500,'EXPIRED','2020-01-01','2020-01-02','2020-01-02')""",(lab["passengers"][0],lab["trip"]),51040,record_property)


def test_financial_trigger_multirow_charges_refunds_and_function(lab,record_property):
    booking=hold(lab)["booking_id"]; c=lab["connection"]
    rows(c,"""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,settled_at)
        VALUES(%s,'CHARGE',250,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME()),
              (%s,'CHARGE',250,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME())""",(booking,uuid4().hex,booking,uuid4().hex))
    cancel(lab,booking)
    rows(c,"""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,settled_at)
        VALUES(%s,'REFUND',100,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME()),
              (%s,'REFUND',100,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME())""",(booking,uuid4().hex,booking,uuid4().hex))
    assert scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(booking,))==Decimal("300.00")
    view=rows(c,"SELECT payment_summary,refundable_balance FROM dbo.vw_BookingPaymentSummary WHERE booking_id=%s",(booking,))[0]
    assert view==dict(payment_summary="REFUND_DUE",refundable_balance=Decimal("300.00"))
    note(record_property,"partial_refund_summary",view)


@pytest.mark.parametrize("kind",["CHARGE","REFUND"])
def test_multirow_aggregate_cap_rolls_back_entire_statement(lab,kind,record_property):
    booking=hold(lab)["booking_id"]; c=lab["connection"]
    if kind=="REFUND": payment(lab,booking); cancel(lab,booking)
    rejected(c,"""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,settled_at)
        VALUES(%s,%s,300,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME()),
              (%s,%s,300,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME())""",
        (booking,kind,uuid4().hex,booking,kind,uuid4().hex),51052,record_property)
    assert scalar(c,"SELECT COUNT(*) FROM dbo.Payment WHERE booking_id=%s AND operation_kind=%s",(booking,kind))==0


def test_pending_refund_cannot_settle_over_cap_and_charge_delete_is_guarded(lab,record_property):
    booking=hold(lab)["booking_id"]; payment(lab,booking); cancel(lab,booking)
    payment(lab,booking,"REFUND",400); pending=payment(lab,booking,"REFUND",200,"PENDING")
    c=lab["connection"]
    rejected(c,"UPDATE dbo.Payment SET payment_status='SUCCEEDED',settled_at=SYSUTCDATETIME() WHERE payment_id=%s",(pending,),51052,record_property)
    rejected(c,"DELETE dbo.Payment WHERE booking_id=%s AND operation_kind='CHARGE'",(booking,),51052,record_property)
    assert scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(booking,))==Decimal("100.00")


def test_terminal_financial_operation_cannot_be_rewritten(lab,record_property):
    booking=hold(lab)["booking_id"]; paid=payment(lab,booking)
    rejected(lab["connection"],"UPDATE dbo.Payment SET amount=400 WHERE payment_id=%s",(paid,),51050,record_property)
    rejected(lab["connection"],"UPDATE dbo.Payment SET payment_status='FAILED' WHERE payment_id=%s",(paid,),51050,record_property)
    cancel(lab,booking)
    # Historical successful charges remain valid after their booking is cancelled.
    rows(lab["connection"],"UPDATE dbo.Payment SET amount=amount WHERE payment_id=%s",(paid,))


def test_refund_function_missing_unpaid_active_and_partial_refund(lab,record_property):
    c=lab["connection"]; booking=hold(lab)["booking_id"]
    assert scalar(c,"SELECT dbo.fn_RefundableAmount(-1)") is None
    assert scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(booking,))==Decimal("0.00")
    unpaid=hold(lab,2)["booking_id"]; cancel(lab,unpaid)
    assert scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(unpaid,))==Decimal("0.00")
    payment(lab,booking)
    rejected(c,"INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,settled_at) VALUES(%s,'REFUND',100,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME())",(booking,uuid4().hex),51051,record_property)
    cancel(lab,booking); assert scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(booking,))==Decimal("500.00")
    payment(lab,booking,"REFUND",125); payment(lab,booking,"REFUND",100,"FAILED")
    remaining=scalar(c,"SELECT dbo.fn_RefundableAmount(%s)",(booking,))
    assert remaining==Decimal("375.00"); note(record_property,"remaining_refund",remaining)


@pytest.mark.parametrize("offset,expected",[(-1,Decimal("500.00")),(0,Decimal("0.00")),(1,Decimal("0.00"))])
def test_refund_departure_boundary(lab,offset,expected,record_property):
    booking=hold(lab)["booking_id"]; payment(lab,booking)
    cancel(lab,booking,lab["departure"]+timedelta(milliseconds=offset))
    actual=scalar(lab["connection"],"SELECT dbo.fn_RefundableAmount(%s)",(booking,))
    assert actual==expected; note(record_property,"refund_at_boundary",actual)


@pytest.mark.parametrize("view,column",[("vw_TripAvailability","capacity"),("vw_BookingPaymentSummary","successful_charges")])
def test_aggregate_view_derived_columns_cannot_be_updated(lab,view,column,record_property):
    hold(lab)
    with pytest.raises(pymssql.DatabaseError) as error:
        rows(lab["connection"],f"UPDATE dbo.{view} SET {column}=999 WHERE trip_id=%s",(lab["trip"],))
    assert error.value.args[0] in (4405,4406)
    note(record_property,"rejected_view_write",error.value.args[0])


def test_inventory_view_handles_zero_capacity_and_expired_blocking_hold(lab,record_property):
    c=lab["connection"]; old_hold(lab)
    assert scalar(c,"SELECT expired_unreleased_holds FROM dbo.vw_TripAvailability WHERE trip_id=%s",(lab["trip"],))==1
    assert scalar(c,"SELECT available_inventory_seats FROM dbo.vw_TripAvailability WHERE trip_id=%s",(lab["trip"],))==2
    rows(c,"DELETE dbo.Booking WHERE trip_id=%s",(lab["trip"],)); rows(c,"DELETE dbo.Trip_Seat WHERE trip_id=%s",(lab["trip"],))
    result=rows(c,"SELECT capacity,confirmed_occupancy_percent,saleable_seats FROM dbo.vw_TripAvailability WHERE trip_id=%s",(lab["trip"],))[0]
    assert result==dict(capacity=0,confirmed_occupancy_percent=Decimal("0.00"),saleable_seats=0)
    note(record_property,"empty_inventory",result)


@pytest.mark.parametrize("path",QUERIES,ids=lambda path:path.stem)
def test_analytics_valid_empty_and_invalid_inputs(path,record_property):
    with sqlserver_connection(database=application_database(),autocommit=True,timeout=120) as connection:
        with connection.cursor() as cursor:
            result=execute_query(cursor,path,region="Lahore")
            assert result["row_count"]>0
            assert execute_query(cursor,path,as_of=datetime(1900,1,1))["rows"]==[]
        rejected(connection,HEADER+path.read_text(),("Quetta",datetime(2026,1,1)),51060,record_property)
        with connection.cursor() as cursor:
            with pytest.raises(pymssql.DatabaseError) as error: execute_query(cursor,path,as_of=None)
            assert error.value.args[0]==51061
        note(record_property,"query_result",{"file":str(path.name),"row_count":result["row_count"],"first_row":result["rows"][0]})


def test_concurrent_hold_has_one_winner(lab,record_property):
    barrier=Barrier(2)
    def claim(passenger):
        with sqlserver_connection(database=application_database(),autocommit=True,timeout=30) as connection:
            barrier.wait(timeout=5)
            try: return {"result":"held",**hold(lab,passenger=passenger,connection=connection)}
            except pymssql.DatabaseError as error:
                assert error.args[0]==51015
                return {"result":"rejected","code":error.args[0]}
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(claim,lab["passengers"]))
    assert sorted(result["result"] for result in outcomes)==["held","rejected"]
    note(record_property,"concurrent_outcomes",outcomes)


def test_concurrent_confirmation_same_event_creates_one_payment(lab,record_property):
    booking=hold(lab)["booking_id"]; event=uuid4().hex; barrier=Barrier(2)
    def settle(_):
        with sqlserver_connection(database=application_database(),autocommit=True,timeout=30) as connection:
            barrier.wait(timeout=5)
            return confirm(lab,booking,event,connection=connection)
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(settle,range(2)))
    assert {result["payment_id"] for result in outcomes}=={outcomes[0]["payment_id"]}
    assert sorted(result["already_processed"] for result in outcomes)==[False,True]
    assert scalar(lab["connection"],"SELECT COUNT(*) FROM dbo.Payment WHERE booking_id=%s",(booking,))==1
    note(record_property,"concurrent_outcomes",outcomes)


def test_two_concurrent_refunds_cannot_overdraw_one_booking(lab,record_property):
    booking=hold(lab)["booking_id"]; payment(lab,booking); cancel(lab,booking)
    barrier=Barrier(2); events=[uuid4().hex,uuid4().hex]
    statement="""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,settled_at)
        VALUES(%s,'REFUND',300,'PHASE5_DIRECT',%s,'SUCCEEDED',SYSUTCDATETIME())"""
    def refund(event):
        with sqlserver_connection(database=application_database(),autocommit=True,timeout=30) as connection:
            barrier.wait(timeout=5)
            try:
                rows(connection,statement,(booking,event))
                return {"event":event,"result":"refunded"}
            except pymssql.DatabaseError as error:
                assert error.args[0] in (51052,1205)
                return {"event":event,"result":"rejected","code":error.args[0]}
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(refund,events))
    assert sorted(item["result"] for item in outcomes)==["refunded","rejected"]
    # If SQL chose a deadlock victim, its transaction was rolled back. Retry
    # that unchanged observation after both workers finish: the cap must reject.
    for item in outcomes:
        if item.get("code")==1205:
            rejected(lab["connection"],statement,(booking,item["event"]),51052,record_property)
    assert scalar(lab["connection"],"SELECT dbo.fn_RefundableAmount(%s)",(booking,))==Decimal("200.00")
    note(record_property,"concurrent_outcomes",outcomes)
