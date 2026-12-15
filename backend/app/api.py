"""Small demonstration API; SQL owns booking/payment state, Mongo stores events."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import hmac
import json
import os
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from bson import Decimal128, Int64, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, StringConstraints
from pymongo.errors import PyMongoError
from pymssql import Error as SqlError
from typing_extensions import Annotated

from .database import mongo_client, required_setting, sqlserver_connection

router = APIRouter(prefix="/api")
bearer = HTTPBearer(auto_error=False)
REGIONS = ("Lahore", "Islamabad", "Karachi")
ROOT = Path(__file__).resolve().parents[2]
GatewayText = Annotated[str, StringConstraints(min_length=1, max_length=128, strip_whitespace=True)]


def _auth(credentials: HTTPAuthorizationCredentials | None, setting: str) -> None:
    try:
        expected = required_setting(setting)
    except ValueError:
        raise HTTPException(503, "API access token is not configured") from None
    if not credentials or credentials.scheme.lower() != "bearer" or not hmac.compare_digest(credentials.credentials, expected):
        raise HTTPException(401, "Valid bearer token required", headers={"WWW-Authenticate": "Bearer"})


def passenger_id(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> int:
    _auth(credentials, "PASSENGER_API_TOKEN")
    try:
        return int(required_setting("PASSENGER_DEMO_ID"))
    except (ValueError, TypeError):
        raise HTTPException(503, "Passenger demo identity is not configured") from None


def admin_access(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    _auth(credentials, "ADMIN_API_TOKEN")


def _database_failure(error: Exception) -> HTTPException:
    # Do not return driver messages: they may contain SQL text or infrastructure details.
    return HTTPException(503, "Database operation failed; retry or contact the administrator")


def _rows(cursor) -> list[dict]:
    return [dict(row) for row in cursor.fetchall()]


def _source(booking_id: int) -> dict:
    with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
        with conn.cursor(as_dict=True) as cur:
            cur.execute("""SELECT b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.booking_status,
                    b.quoted_fare,b.row_version,r.owner_region,t.departure_at
                FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id
                JOIN dbo.Route r ON r.route_id=t.route_id WHERE b.booking_id=%s""", (booking_id,))
            row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Booking not found")
    result = dict(row)
    result["source_version"] = bytes(result["row_version"]).hex()
    return result


def _activity(source: dict, event: str, actor: str, correlation_id: str | None = None) -> dict:
    return {
        "_id": uuid4().hex,
        "region": source["owner_region"], "schema_version": 1,
        "booking_id": Int64(source["booking_id"]), "source": "SQL_SERVER",
        "source_version": source["source_version"], "occurred_at": datetime.now(timezone.utc),
        "activity_type": event, "actor": {"type": actor, "reference": str(source["passenger_id"])},
        "details": {"channel": "API", "seat_no": int(source["seat_no"]),
                    "correlation_id": correlation_id or uuid4().hex},
    }


def _payment_event(source: dict, payment: dict, event_key: str) -> dict:
    stable_id = uuid5(NAMESPACE_URL, f"safarlink-payment:{event_key}").hex
    return {
        "_id": stable_id, "region": source["owner_region"], "schema_version": 1,
        "booking_id": Int64(source["booking_id"]), "source": "SQL_SERVER",
        "source_version": source["source_version"], "occurred_at": datetime.now(timezone.utc),
        "payment_id": Int64(payment["payment_id"]), "operation_kind": payment["operation_kind"],
        "status": payment["payment_status"], "amount": Decimal128(str(payment["amount"])), "currency": "PKR",
        "gateway": {"provider": payment["gateway_provider"], "event_id": payment["gateway_event_id"]},
    }


def _enqueue(cur, document: dict, collection: str) -> None:
    payload = json_util.dumps(document, json_options=CANONICAL_JSON_OPTIONS)
    cur.execute("""IF NOT EXISTS (SELECT 1 FROM dbo.ApiEventOutbox WITH(UPDLOCK,HOLDLOCK) WHERE event_id=%s)
        INSERT dbo.ApiEventOutbox(event_id,collection_name,payload) VALUES(%s,%s,%s)""",
        (document["_id"], document["_id"], collection, payload))


def _deliver_outbox(event_id: str | None = None, limit: int = 100) -> dict:
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
            with conn.cursor(as_dict=True) as cur:
                if event_id:
                    cur.execute("SELECT TOP (1) event_id,collection_name,payload FROM dbo.ApiEventOutbox WHERE event_id=%s AND synced_at IS NULL", (event_id,))
                else:
                    cur.execute("SELECT TOP (%s) event_id,collection_name,payload FROM dbo.ApiEventOutbox WITH(READPAST) WHERE synced_at IS NULL ORDER BY created_at", (limit,))
                pending = _rows(cur)
        delivered, failed = 0, 0
        if not pending:
            return {"delivered": 0, "pending": 0}
        with mongo_client() as client:
            db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
            for item in pending:
                try:
                    document = json_util.loads(item["payload"])
                    db[item["collection_name"]].replace_one({"_id": item["event_id"]}, document, upsert=True)
                    with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
                        with conn.cursor() as cur:
                            cur.execute("UPDATE dbo.ApiEventOutbox SET attempts=attempts+1,synced_at=SYSUTCDATETIME(),last_error=NULL WHERE event_id=%s", (item["event_id"],))
                        conn.commit()
                    delivered += 1
                except Exception as error:
                    with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
                        with conn.cursor() as cur:
                            cur.execute("UPDATE dbo.ApiEventOutbox SET attempts=attempts+1,last_error=%s WHERE event_id=%s",
                                        (type(error).__name__[:40], item["event_id"]))
                        conn.commit()
                    failed += 1
        return {"delivered": delivered, "pending": failed}
    except (SqlError, PyMongoError, ConnectionError, ValueError):
        return {"delivered": 0, "pending": 1}


class HoldRequest(BaseModel):
    trip_id: int = Field(gt=0)
    seat_no: int = Field(ge=1, le=80)
    hold_minutes: int = Field(default=15, ge=1, le=15)


class ConfirmRequest(BaseModel):
    booking_id: int = Field(gt=0)
    gateway_event_id: GatewayText
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    simulate_success: bool = True


class ReviewRequest(BaseModel):
    booking_id: int = Field(gt=0)
    rating: int = Field(ge=1, le=5)
    title: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=2000)
    tags: list[Literal["PUNCTUAL", "COMFORTABLE", "CLEAN", "FRIENDLY_STAFF", "DELAYED"]] = Field(default_factory=list, max_length=10)
    aspects: dict[str, int] = Field(default_factory=dict)
    idempotency_key: UUID


class StatusUpdate(BaseModel):
    status: str = Field(min_length=1, max_length=12)


@router.get("/passenger/trips/search")
def search_trips(origin: str = Query(min_length=1, max_length=120), destination: str = Query(min_length=1, max_length=120),
                 departure_date: date = Query(...), _passenger: int = Depends(passenger_id)):
    start = datetime.combine(departure_date, time.min)
    end = start + timedelta(days=1)
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("""WITH Endpoints AS (
                SELECT route_id,MIN(segment_no) first_segment,MAX(segment_no) last_segment
                FROM dbo.Route_Segment GROUP BY route_id)
                SELECT TOP (100) a.trip_id,a.route_id,r.route_name,r.owner_region,
                    o.terminal_name origin,d.terminal_name destination,a.departure_at,a.arrival_at,
                    a.trip_status,v.capacity,v.saleable_seats,v.confirmed_occupancy_percent,prices.minimum_fare
                FROM dbo.Trip a JOIN dbo.Route r ON r.route_id=a.route_id
                JOIN Endpoints e ON e.route_id=r.route_id
                JOIN dbo.Route_Segment s1 ON s1.route_id=e.route_id AND s1.segment_no=e.first_segment
                JOIN dbo.Route_Segment s2 ON s2.route_id=e.route_id AND s2.segment_no=e.last_segment
                JOIN dbo.Terminal o ON o.terminal_id=s1.from_terminal_id
                JOIN dbo.Terminal d ON d.terminal_id=s2.to_terminal_id
                JOIN dbo.vw_TripAvailability v ON v.trip_id=a.trip_id
                OUTER APPLY (SELECT MIN(list_fare) minimum_fare FROM dbo.Trip_Seat WHERE trip_id=a.trip_id) prices
                WHERE (o.terminal_name LIKE %s OR o.terminal_code LIKE %s)
                    AND (d.terminal_name LIKE %s OR d.terminal_code LIKE %s)
                    AND a.departure_at >= %s AND a.departure_at < %s
                    AND v.saleable_seats>0 ORDER BY a.departure_at""",
                (f"%{origin}%", f"%{origin}%", f"%{destination}%", f"%{destination}%", start, end))
            return {"items": _rows(cur)}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.get("/passenger/trips/{trip_id}/seats")
def available_seats(trip_id: int, _passenger: int = Depends(passenger_id)):
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("""SELECT s.trip_id,s.seat_no,s.seat_label,s.seat_class,s.list_fare,
                CASE WHEN b.booking_status='CONFIRMED' THEN 'BOOKED'
                     WHEN b.booking_status='HELD' AND b.hold_expires_at>SYSUTCDATETIME() THEN 'HELD'
                     ELSE 'AVAILABLE' END seat_status
                FROM dbo.Trip_Seat s LEFT JOIN dbo.Booking b ON b.trip_id=s.trip_id AND b.seat_no=s.seat_no AND b.released_at IS NULL
                WHERE s.trip_id=%s ORDER BY s.seat_no""", (trip_id,))
            rows = _rows(cur)
        if not rows:
            raise HTTPException(404, "Trip seat inventory not found")
        return {"trip_id": trip_id, "items": rows}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.post("/passenger/bookings/hold", status_code=201)
def hold_seat(body: HoldRequest, pid: int = Depends(passenger_id)):
    event_id = uuid4().hex
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
            with conn.cursor(as_dict=True) as cur:
                cur.execute("EXEC dbo.usp_HoldSeat %s,%s,%s,%s", (pid, body.trip_id, body.seat_no, body.hold_minutes))
                booking = dict(cur.fetchone())
                cur.execute("""SELECT b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.booking_status,b.quoted_fare,
                        b.row_version,r.owner_region,t.departure_at
                    FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
                    WHERE b.booking_id=%s""", (booking["booking_id"],))
                source = dict(cur.fetchone()); source["source_version"] = bytes(source.pop("row_version")).hex()
                activity = _activity(source, "HOLD_CREATED", "PASSENGER", event_id)
                _enqueue(cur, activity, "Booking_Activity")
            conn.commit()
        sync = _deliver_outbox(event_id)
        return {"booking": booking, "event_sync": "synced" if sync["delivered"] else "pending_retry"}
    except ConnectionError as error:
        raise _database_failure(error)
    except SqlError:
        raise HTTPException(409, "Seat hold was rejected by booking constraints or database rules") from None


@router.post("/passenger/bookings/confirm")
def confirm_booking(body: ConfirmRequest, pid: int = Depends(passenger_id)):
    event_key = f"SAFARLINK_DEMO:{body.gateway_event_id}"
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
            with conn.cursor(as_dict=True) as cur:
                cur.execute("SELECT passenger_id FROM dbo.Booking WHERE booking_id=%s", (body.booking_id,))
                owner = cur.fetchone()
                if not owner or int(owner["passenger_id"]) != pid:
                    raise HTTPException(404, "Booking not found")
                cur.execute("EXEC dbo.usp_ConfirmBooking %s,%s,%s,%s,%s",
                            (body.booking_id, "SAFARLINK_DEMO", body.gateway_event_id, body.amount, int(body.simulate_success)))
                result = dict(cur.fetchone())
                cur.execute("""SELECT p.payment_id,p.booking_id,p.operation_kind,p.amount,p.payment_status,
                        p.gateway_provider,p.gateway_event_id,b.passenger_id,b.trip_id,b.seat_no,b.row_version,r.owner_region
                    FROM dbo.Payment p JOIN dbo.Booking b ON b.booking_id=p.booking_id
                    JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
                    WHERE p.gateway_provider=%s AND p.gateway_event_id=%s""", ("SAFARLINK_DEMO", body.gateway_event_id))
                payment = dict(cur.fetchone())
                payment_source = {**payment, "source_version": bytes(payment.pop("row_version")).hex()}
                doc = _payment_event(payment_source, payment, event_key)
                _enqueue(cur, doc, "Payment_Event")
                if not result.get("already_processed"):
                    source = {**payment_source, "booking_status": result["booking_status"]}
                    _enqueue(cur, _activity(source, "BOOKING_CONFIRMED", "PASSENGER"), "Booking_Activity")
            conn.commit()
        sync = _deliver_outbox(limit=10)
        return {**result, "event_sync": "synced" if sync["pending"] == 0 else "pending_retry"}
    except HTTPException:
        raise
    except ConnectionError as error:
        raise _database_failure(error)
    except SqlError:
        raise HTTPException(409, "Confirmation was rejected by payment idempotency or booking rules") from None


@router.get("/passenger/bookings")
def passenger_bookings(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), pid: int = Depends(passenger_id)):
    offset = (page - 1) * page_size
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT COUNT_BIG(*) total FROM dbo.vw_BookingPaymentSummary WHERE passenger_id=%s", (pid,))
            total = int(cur.fetchone()["total"])
            cur.execute("SELECT * FROM dbo.vw_BookingPaymentSummary WHERE passenger_id=%s ORDER BY created_at DESC OFFSET %s ROWS FETCH NEXT %s ROWS ONLY", (pid, offset, page_size))
            return {"total": total, "page": page, "page_size": page_size, "items": _rows(cur)}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.post("/passenger/bookings/{booking_id}/cancel")
def cancel_booking(booking_id: int, pid: int = Depends(passenger_id)):
    activity_id = uuid4().hex
    refund_key = uuid4().hex
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn:
            with conn.cursor(as_dict=True) as cur:
                cur.execute("""SELECT b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.booking_status,b.row_version,r.owner_region
                    FROM dbo.Booking b WITH(UPDLOCK,HOLDLOCK) JOIN dbo.Trip t ON t.trip_id=b.trip_id
                    JOIN dbo.Route r ON r.route_id=t.route_id WHERE b.booking_id=%s""", (booking_id,))
                source = cur.fetchone()
                if not source or int(source["passenger_id"]) != pid:
                    raise HTTPException(404, "Booking not found")
                source = dict(source)
                if source["booking_status"] == "CANCELLED":
                    conn.rollback()
                    return {"booking_id": booking_id, "status": "CANCELLED", "already_cancelled": True}
                if source["booking_status"] not in ("HELD", "CONFIRMED"):
                    raise HTTPException(409, "Booking cannot be cancelled in its current state")
                cur.execute("DECLARE @cancelled_at datetime2(3)=SYSUTCDATETIME(); UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=@cancelled_at,released_at=@cancelled_at WHERE booking_id=%s", (booking_id,))
                cur.execute("SELECT dbo.fn_RefundableAmount(%s) AS amount", (booking_id,))
                eligible = cur.fetchone()["amount"]
                refund = None
                if eligible and Decimal(eligible) > 0:
                    cur.execute("""DECLARE @now datetime2(3)=SYSUTCDATETIME();
                        INSERT dbo.Payment(booking_id,operation_kind,amount,payment_status,gateway_provider,gateway_event_id,created_at,settled_at)
                        VALUES(%s,'REFUND',%s,'SUCCEEDED','SAFARLINK_DEMO',%s,@now,@now);
                        SELECT CONVERT(bigint,SCOPE_IDENTITY()) payment_id""", (booking_id, eligible, f"refund-{refund_key}"))
                    refund = {"payment_id": int(cur.fetchone()["payment_id"]), "amount": str(eligible), "status": "SUCCEEDED"}
                cur.execute("""SELECT b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.booking_status,b.row_version,r.owner_region
                    FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id WHERE b.booking_id=%s""", (booking_id,))
                source = dict(cur.fetchone()); source["source_version"] = bytes(source.pop("row_version")).hex()
                _enqueue(cur, _activity(source, "BOOKING_CANCELLED", "PASSENGER", activity_id), "Booking_Activity")
                if refund:
                    cur.execute("""SELECT p.payment_id,p.operation_kind,p.amount,p.payment_status,p.gateway_provider,p.gateway_event_id,
                            b.booking_id,b.passenger_id,b.trip_id,b.seat_no,b.row_version,r.owner_region
                        FROM dbo.Payment p JOIN dbo.Booking b ON b.booking_id=p.booking_id
                        JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id WHERE p.payment_id=%s""", (refund["payment_id"],))
                    payment = dict(cur.fetchone()); pay_source = {**payment, "source_version": bytes(payment.pop("row_version")).hex()}
                    event = _payment_event(pay_source, payment, f"SAFARLINK_DEMO:refund-{refund_key}")
                    _enqueue(cur, event, "Payment_Event")
            conn.commit()
        sync = _deliver_outbox(limit=10)
        return {"booking_id": booking_id, "status": "CANCELLED", "refund": refund,
                "event_sync": "synced" if sync["pending"] == 0 else "pending_retry"}
    except HTTPException:
        raise
    except ConnectionError as error:
        raise _database_failure(error)
    except SqlError:
        raise HTTPException(409, "Cancellation or refund was rejected by database rules") from None


@router.post("/passenger/reviews", status_code=201)
def submit_review(body: ReviewRequest, pid: int = Depends(passenger_id)):
    if set(body.aspects) - {"punctuality", "cleanliness", "comfort"} or any(v < 1 or v > 5 for v in body.aspects.values()):
        raise HTTPException(422, "Review aspects must be punctuality, cleanliness or comfort ratings from 1 to 5")
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("""SELECT TOP (1) b.booking_id,b.trip_id,r.owner_region FROM dbo.Booking b
                JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
                WHERE b.booking_id=%s AND b.passenger_id=%s AND b.booking_status IN ('CONFIRMED','CANCELLED') AND t.trip_status='COMPLETED'""",
                (body.booking_id, pid))
            booking = cur.fetchone()
        if not booking:
            raise HTTPException(409, "A review requires your completed confirmed trip")
        if not body.title.strip() or not body.text.strip():
            raise HTTPException(422, "Review title and text cannot be blank")
        review_id = uuid5(NAMESPACE_URL, f"safarlink-review:{pid}:{body.idempotency_key}").hex
        doc = {"_id": review_id, "region": booking["owner_region"], "schema_version": 1,
               "booking_id": Int64(body.booking_id), "source": "PASSENGER", "passenger_id": Int64(pid),
               "trip_id": Int64(booking["trip_id"]), "created_at": datetime.now(timezone.utc),
               "revision": 1, "rating": body.rating, "title": body.title.strip(),
               "text": body.text.strip(), "tags": list(dict.fromkeys(body.tags)), "aspects": body.aspects,
               "moderation": {"status": "PENDING"}}
        with mongo_client() as client:
            collection = client[os.getenv("MONGODB_DATABASE", "safarlink")]["Passenger_Review"]
            collection.replace_one({"_id": review_id}, doc, upsert=True)
        return {"review_id": review_id, "status": "PENDING"}
    except HTTPException:
        raise
    except (SqlError, PyMongoError, ConnectionError) as error:
        raise _database_failure(error)


def _admin_list(table: str, columns: str, page: int, page_size: int):
    offset = (page - 1) * page_size
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute(f"SELECT COUNT_BIG(*) total FROM dbo.[{table}]")
            total = int(cur.fetchone()["total"])
            cur.execute(f"SELECT {columns} FROM dbo.[{table}] ORDER BY 1 OFFSET %s ROWS FETCH NEXT %s ROWS ONLY", (offset, page_size))
            return {"total": total, "page": page, "page_size": page_size, "items": _rows(cur)}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.get("/admin/buses", dependencies=[Depends(admin_access)])
def admin_buses(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    return _admin_list("Bus", "bus_id,registration_no,vehicle_label,service_class,home_region,operational_status", page, page_size)


@router.patch("/admin/buses/{bus_id}", dependencies=[Depends(admin_access)])
def update_bus(bus_id: int, body: StatusUpdate):
    return _set_status("Bus", "bus_id", bus_id, body.status, {"ACTIVE", "MAINTENANCE", "RETIRED"}, "operational_status")


@router.get("/admin/routes", dependencies=[Depends(admin_access)])
def admin_routes(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    return _admin_list("Route", "route_id,route_code,route_name,owner_region,route_status", page, page_size)


@router.patch("/admin/routes/{route_id}", dependencies=[Depends(admin_access)])
def update_route(route_id: int, body: StatusUpdate):
    return _set_status("Route", "route_id", route_id, body.status, {"DRAFT", "ACTIVE", "RETIRED"}, "route_status")


@router.get("/admin/trips", dependencies=[Depends(admin_access)])
def admin_trips(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    return _admin_list("Trip", "trip_id,route_id,bus_id,departure_at,arrival_at,trip_status", page, page_size)


@router.patch("/admin/trips/{trip_id}", dependencies=[Depends(admin_access)])
def update_trip(trip_id: int, body: StatusUpdate):
    return _set_status("Trip", "trip_id", trip_id, body.status,
                       {"SCHEDULED", "BOARDING", "DEPARTED", "COMPLETED", "CANCELLED"}, "trip_status")


def _set_status(table: str, key: str, identity: int, status: str, choices: set[str], column: str):
    if status not in choices:
        raise HTTPException(422, f"Invalid {column} value")
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor() as cur:
            cur.execute(f"UPDATE dbo.[{table}] SET {column}=%s WHERE [{key}]=%s", (status, identity))
            if not cur.rowcount:
                conn.rollback(); raise HTTPException(404, f"{table} not found")
            conn.commit()
        return {key: identity, column: status}
    except HTTPException:
        raise
    except ConnectionError as error:
        raise _database_failure(error)
    except SqlError:
        raise HTTPException(409, f"{table} status change violates database rules") from None


@router.get("/admin/passengers", dependencies=[Depends(admin_access)])
def admin_passengers(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    return _admin_list("Passenger", "passenger_id,full_name,email,phone,home_region,created_at", page, page_size)


@router.get("/admin/bookings", dependencies=[Depends(admin_access)])
def admin_bookings(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), region: str | None = None):
    offset = (page - 1) * page_size
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            where, args = ("WHERE owner_region=%s", (region,)) if region else ("", ())
            cur.execute(f"SELECT COUNT_BIG(*) total FROM dbo.vw_BookingPaymentSummary {where}", args)
            total = int(cur.fetchone()["total"])
            cur.execute(f"SELECT * FROM dbo.vw_BookingPaymentSummary {where} ORDER BY created_at DESC OFFSET %s ROWS FETCH NEXT %s ROWS ONLY", (*args, offset, page_size))
            return {"total": total, "page": page, "page_size": page_size, "items": _rows(cur)}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.get("/admin/analytics", dependencies=[Depends(admin_access)])
def admin_analytics(from_date: date | None = None, to_date: date | None = None, region: str | None = None):
    if region and region not in REGIONS:
        raise HTTPException(422, "Unknown region")
    start = datetime.combine(from_date, time.min) if from_date else datetime(1900, 1, 1)
    end = datetime.combine(to_date + timedelta(days=1), time.min) if to_date else datetime(9999, 1, 1)
    if end <= start:
        raise HTTPException(422, "to_date must not be before from_date")
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("""SELECT owner_region,SUM(successful_charges) successful_charges,
                SUM(successful_refunds) successful_refunds,SUM(net_paid) net_revenue,COUNT_BIG(*) bookings
                FROM dbo.vw_BookingPaymentSummary WHERE created_at>=%s AND created_at<%s
                AND (%s IS NULL OR owner_region=%s) GROUP BY owner_region ORDER BY owner_region""", (start, end, region, region))
            revenue = _rows(cur)
            cur.execute("""SELECT owner_region,COUNT_BIG(*) trips,AVG(confirmed_occupancy_percent) average_occupancy_percent
                FROM dbo.vw_TripAvailability WHERE departure_at>=%s AND departure_at<%s
                AND (%s IS NULL OR owner_region=%s) GROUP BY owner_region ORDER BY owner_region""", (start, end, region, region))
            occupancy = _rows(cur)
            return {"revenue": revenue, "occupancy": occupancy}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


@router.get("/admin/mongodb/health", dependencies=[Depends(admin_access)])
def mongodb_health():
    try:
        with mongo_client() as client:
            client.admin.command("ping")
            shards = client.admin.command("listShards")["shards"]
            db = client[os.getenv("MONGODB_DATABASE", "safarlink")]
            counts = {name: {region: db[name].count_documents({"region": region}) for region in REGIONS}
                      for name in ("Booking_Activity", "Payment_Event", "Passenger_Review")}
            return {"status": "ok", "router": "mongos", "shards": [{"id": s["_id"], "replica_set": s.get("host")} for s in shards],
                    "regional_counts": counts}
    except (PyMongoError, ConnectionError, KeyError) as error:
        raise _database_failure(error)


@router.post("/admin/mongodb/outbox/retry", dependencies=[Depends(admin_access)])
def retry_outbox(limit: int = Query(100, ge=1, le=1000)):
    result = _deliver_outbox(limit=limit)
    if result["pending"]:
        raise HTTPException(503, "Some synchronization events remain pending; retry later")
    return result


@router.get("/admin/outbox/status", dependencies=[Depends(admin_access)])
def outbox_status():
    try:
        with sqlserver_connection(database=os.getenv("SQLSERVER_APP_DATABASE", "safarlink")) as conn, conn.cursor(as_dict=True) as cur:
            cur.execute("""SELECT COUNT_BIG(*) pending_events,COALESCE(MAX(attempts),0) maximum_attempts,
                MIN(created_at) oldest_pending FROM dbo.ApiEventOutbox WHERE synced_at IS NULL""")
            pending = dict(cur.fetchone())
            cur.execute("SELECT COUNT_BIG(*) synced_events FROM dbo.ApiEventOutbox WHERE synced_at IS NOT NULL")
            synced = int(cur.fetchone()["synced_events"])
        return {"pending_events": int(pending["pending_events"]), "synced_events": synced,
                "maximum_attempts": int(pending["maximum_attempts"]), "oldest_pending": pending["oldest_pending"]}
    except (SqlError, ConnectionError) as error:
        raise _database_failure(error)


def _evidence_file(relative_path: str) -> dict:
    path = ROOT / "evidence" / relative_path
    if not path.is_file():
        raise HTTPException(503, "Recorded lab evidence is unavailable")
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        raise HTTPException(503, "Recorded lab evidence could not be read") from None


@router.get("/admin/lab/evidence", dependencies=[Depends(admin_access)])
def lab_evidence():
    """Return a compact view of checked-in run artifacts; values are historical measurements."""
    p4 = _evidence_file("phase4_summary.json")
    p5 = _evidence_file("phase5_summary.json")
    p6 = _evidence_file("phase6_workload/workload.json")
    p6_write = _evidence_file("phase6_experiments/write_tradeoff/write_tradeoff.json")
    p6_hash = _evidence_file("phase6_experiments/hash/hash_comparison.json")
    p7 = _evidence_file("phase7/phase7_results.json")
    p8 = _evidence_file("phase8/phase8_results.json")
    phase6_queries = {}
    for name, query in p6["queries"].items():
        comp = query["comparison"]
        phase6_queries[name] = {variant: {"median_server_elapsed_ms": values["median_server_elapsed_ms"],
                                          "median_logical_reads": values["median_logical_reads"]}
                                for variant, values in comp.items() if variant in {"baseline", "combined"}}
    recovery = p7["4_5_recovery"]["backup_restore"]
    return {
        "label": "Recorded measurements from saved project evidence; not live performance values",
        "phase4": {"captured_at": p4["captured_at"], "total_records": p4["total_records"],
                   "generation_seconds": p4["timings_seconds"]["generation"],
                   "initial_load_seconds": p4["timings_seconds"]["initial_full_load"],
                   "verification_checks_passed": p4["verification_checks_passed"],
                   "irregular_record_percent": p4["irregular_records"]["percentage"]},
        "phase5": {"captured_at": p5["captured_at"], "analytics_queries": p5["analytics"]["queries"],
                   "verified_tests": p5["tests"]["passed"]},
        "phase6": {"captured_at": p6["captured_at"], "query_measurements": phase6_queries,
                   "btree_hash_rows": p6_hash["payload_rows"], "btree_hash_payloads_identical": p6_hash["payload_fingerprints_identical"],
                   "btree_hash_mechanism": p6_hash["mechanism"],
                   "btree_hash_equality": {kind: {"logical_reads": stats["logical_reads"],
                                                   "server_elapsed_ms": stats["server_elapsed_ms"]}
                                           for kind, stats in p6_hash["single_equality_plans"].items()},
                   "write_tradeoff": {"unindexed_read_ms": p6_write["summary"]["unindexed"]["read"]["median_client_wall_ms"],
                                      "indexed_read_ms": p6_write["summary"]["indexed"]["read"]["median_client_wall_ms"],
                                      "unindexed_write_rows_per_second": p6_write["summary"]["unindexed"]["median_updated_rows_per_second"],
                                      "indexed_write_rows_per_second": p6_write["summary"]["indexed"]["median_updated_rows_per_second"],
                                      "index_bytes": p6_write["summary"]["indexed"]["median_index_reserved_bytes"]}},
        "phase7": {"captured_at": p7["generated_at"], "deadlock_error": p7["4_4_deadlock"]["detected_deadlock_error"],
                   "deadlock_graph_captured": p7["4_4_deadlock"]["sql_server_system_health_deadlock_graph_captured"],
                   "restore_elapsed_ms": recovery["restore_elapsed_ms"], "rpo_target_met": recovery["rpo_target_met"],
                   "rto_target_met": recovery["rto_target_met"]},
        "phase8": {"captured_at": p8["capturedAt"], "status": p8["status"],
                   "cross_shard_commit_ms": p8["distributedTransactions"]["successfulCrossShardTransaction"]["commitElapsedMs"],
                   "automatic_election_ms": p8["primaryFailover"]["automaticElectionElapsedMs"],
                   "cluster_restored_healthy": p8["clusterRestoredHealthy"]},
    }
