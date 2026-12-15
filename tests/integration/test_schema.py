"""Real constraint/validator/routing tests. All fixture records are removed."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from threading import Barrier
from uuid import uuid4

from bson import Decimal128
import pymssql
from pymongo.errors import DuplicateKeyError, WriteError
import pytest

from backend.app.database import mongo_client, sqlserver_connection
from scripts.initialize_schema import application_database, initialize_mongo, initialize_sql
from scripts.infra_common import TOPOLOGY

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("SAFARLINK_INTEGRATION") != "1", reason="Enable explicitly against initialized project databases")]

BASE = datetime(2030, 1, 1)


def identity(connection, statement, values=()):
    # Tables with DML triggers require OUTPUT INTO, not a direct OUTPUT rowset.
    if "INSERT dbo.Booking(" in statement or "INSERT dbo.Payment(" in statement:
        column = "booking_id" if "INSERT dbo.Booking(" in statement else "payment_id"
        statement = ("DECLARE @new TABLE(id bigint); " + statement.replace(
            f"OUTPUT INSERTED.{column}", f"OUTPUT INSERTED.{column} INTO @new") + "; SELECT id FROM @new")
    with connection.cursor() as cursor:
        cursor.execute(statement, values)
        return cursor.fetchone()[0]


def execute(connection, statement, values=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, values)


def rejected(connection, statement, values=(), codes=(547,)):
    execute(connection, "SAVE TRANSACTION constraint_probe")
    try:
        with pytest.raises(pymssql.DatabaseError) as error:
            execute(connection, statement, values)
        assert error.value.args[0] in codes
    finally:
        execute(connection, "ROLLBACK TRANSACTION constraint_probe")


def new_booking(seed, connection=None, passenger=None, created=BASE):
    connection = connection or seed["connection"]
    booking = identity(connection, """INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare,created_at,hold_expires_at)
        OUTPUT INSERTED.booking_id VALUES(%s,%s,1,500.00,%s,%s)""",
        (passenger or seed["passengers"][0], seed["trip"], created, created + timedelta(minutes=15)))
    seed["bookings"].append(booking)
    return booking


@pytest.fixture
def sql_seed():
    token = uuid4().hex[:16]
    with sqlserver_connection(database=application_database()) as connection:
        seed = {"connection": connection, "bookings": []}
        seed["passengers"] = [identity(connection, """INSERT dbo.Passenger(full_name,email,phone,home_region)
            OUTPUT INSERTED.passenger_id VALUES(N'Schema verification',NULL,'+923000000000','Lahore')""") for _ in range(2)]
        seed["bus"] = identity(connection, """INSERT dbo.Bus(registration_no,vehicle_label,service_class,home_region)
            OUTPUT INSERTED.bus_id VALUES(%s,N'Temporary verification bus','STANDARD','Lahore')""", (token,))
        seed["terminals"] = [identity(connection, """INSERT dbo.Terminal(terminal_code,terminal_name,region,address)
            OUTPUT INSERTED.terminal_id VALUES(%s,N'Verification terminal','Lahore',N'Synthetic test address')""", (token+str(i),)) for i in (1,2)]
        seed["route"] = identity(connection, """INSERT dbo.Route(route_code,route_name,owner_region)
            OUTPUT INSERTED.route_id VALUES(%s,N'Verification route','Lahore')""", (token,))
        execute(connection, "INSERT dbo.Route_Segment VALUES(%s,1,%s,%s,100.00,90)", (seed["route"], *seed["terminals"]))
        seed["trip"] = identity(connection, """INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at)
            OUTPUT INSERTED.trip_id VALUES(%s,%s,%s,%s)""", (seed["route"], seed["bus"], BASE+timedelta(days=2), BASE+timedelta(days=2,hours=2)))
        for number in (1,2):
            execute(connection, "INSERT dbo.Trip_Seat VALUES(%s,%s,%s,'STANDARD',500.00)", (seed["trip"], number, str(number)))
        try:
            yield seed
        finally:
            connection.rollback()
            # The concurrency test commits its own fixtures; delete only those generated IDs.
            for booking in seed["bookings"]:
                execute(connection, "DELETE dbo.Payment WHERE booking_id=%s", (booking,))
                execute(connection, "DELETE dbo.Booking WHERE booking_id=%s", (booking,))
            execute(connection, "DELETE dbo.Trip_Seat WHERE trip_id=%s", (seed["trip"],))
            execute(connection, "DELETE dbo.Trip WHERE trip_id=%s", (seed["trip"],))
            execute(connection, "DELETE dbo.Route_Segment WHERE route_id=%s", (seed["route"],))
            execute(connection, "DELETE dbo.Route WHERE route_id=%s", (seed["route"],))
            execute(connection, "DELETE dbo.Bus WHERE bus_id=%s", (seed["bus"],))
            for terminal in seed["terminals"]:
                execute(connection, "DELETE dbo.Terminal WHERE terminal_id=%s", (terminal,))
            for passenger in seed["passengers"]:
                execute(connection, "DELETE dbo.Passenger WHERE passenger_id=%s", (passenger,))
            connection.commit()


def test_sql_catalog_and_correctness_indexes():
    with sqlserver_connection(database=application_database()) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')")
            assert {row[0] for row in cursor.fetchall()} == {"Passenger","Bus","Terminal","Route","Route_Segment","Trip","Trip_Seat","Booking","Payment"}
            cursor.execute("SELECT COUNT(*) FROM sys.foreign_keys WHERE is_disabled=0 AND is_not_trusted=0")
            assert cursor.fetchone()[0] == 9
            cursor.execute("SELECT COUNT(*) FROM sys.check_constraints WHERE is_disabled=0 AND is_not_trusted=0")
            assert cursor.fetchone()[0] == 37
            cursor.execute("SELECT COUNT(*) FROM sys.columns WHERE object_id IN (SELECT object_id FROM sys.tables) AND system_type_id IN (59,62,60,122)")
            assert cursor.fetchone()[0] == 0
            for table, column in (("Payment","amount"),("Booking","quoted_fare"),("Trip_Seat","list_fare")):
                cursor.execute("SELECT TYPE_NAME(system_type_id),precision,scale FROM sys.columns WHERE object_id=OBJECT_ID(%s) AND name=%s", ("dbo."+table,column))
                assert cursor.fetchone() == ("decimal",12,2)
            cursor.execute("SELECT name,is_unique,has_filter FROM sys.indexes WHERE name IN ('UX_Booking_ActiveSeat','UX_Payment_GatewayEvent','UX_Passenger_Email')")
            rows=cursor.fetchall()
            assert len(rows)==3 and all(row[1:] == (True,True) for row in rows)


@pytest.mark.parametrize("table,column,value", [
    ("Passenger","home_region","Quetta"),("Passenger","home_region","lahore"),
    ("Bus","operational_status","BROKEN"),("Route","route_status","UNKNOWN"),
    ("Trip","trip_status","TELEPORTED"),("Trip_Seat","seat_class","UNKNOWN"),
    ("Trip_Seat","list_fare",Decimal("-0.01")),
])
def test_sql_enum_and_amount_checks(sql_seed,table,column,value):
    # Identifiers above are fixed test parameters, never user input.
    scope={"Passenger":("passenger_id",sql_seed["passengers"][0]),"Bus":("bus_id",sql_seed["bus"]),
           "Route":("route_id",sql_seed["route"]),"Trip":("trip_id",sql_seed["trip"]),
           "Trip_Seat":("trip_id",sql_seed["trip"])}
    key,identity_value=scope[table]
    rejected(sql_seed["connection"],f"UPDATE dbo.{table} SET {column}=%s WHERE {key}=%s",(value,identity_value))


@pytest.mark.parametrize("case", ["unknown_passenger","unknown_seat","unknown_route","unknown_bus","unknown_terminal","unknown_to_terminal","unknown_segment_route","unknown_inventory_trip","unknown_booking_trip","same_endpoints","bad_sequence","negative_distance","bad_trip_times","seat_zero","seat_81","duplicate_seat_label","duplicate_segment","duplicate_bus_departure"])
def test_sql_relationships_and_inventory(sql_seed,case):
    s=sql_seed; c=s["connection"]
    cases={
        "unknown_passenger":("INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare) VALUES(-1,%s,1,500)",(s["trip"],),(547,)),
        "unknown_seat":("INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare) VALUES(%s,%s,3,500)",(s["passengers"][0],s["trip"]),(547,)),
        "unknown_route":("UPDATE dbo.Trip SET route_id=-1 WHERE trip_id=%s",(s["trip"],),(547,)),
        "unknown_bus":("UPDATE dbo.Trip SET bus_id=-1 WHERE trip_id=%s",(s["trip"],),(547,)),
        "unknown_terminal":("UPDATE dbo.Route_Segment SET from_terminal_id=-1 WHERE route_id=%s",(s["route"],),(547,)),
        "unknown_to_terminal":("UPDATE dbo.Route_Segment SET to_terminal_id=-1 WHERE route_id=%s",(s["route"],),(547,)),
        "unknown_segment_route":("INSERT dbo.Route_Segment VALUES(-1,1,%s,%s,1,1)",tuple(s["terminals"]),(547,)),
        "unknown_inventory_trip":("INSERT dbo.Trip_Seat VALUES(-1,1,'1','STANDARD',500)",(),(547,)),
        "unknown_booking_trip":("INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare) VALUES(%s,-1,1,500)",(s["passengers"][0],),(547,)),
        "same_endpoints":("UPDATE dbo.Route_Segment SET to_terminal_id=from_terminal_id WHERE route_id=%s",(s["route"],),(547,)),
        "bad_sequence":("UPDATE dbo.Route_Segment SET segment_no=0 WHERE route_id=%s",(s["route"],),(547,)),
        "negative_distance":("UPDATE dbo.Route_Segment SET distance_km=-1 WHERE route_id=%s",(s["route"],),(547,)),
        "bad_trip_times":("UPDATE dbo.Trip SET arrival_at=departure_at WHERE trip_id=%s",(s["trip"],),(547,)),
        "seat_zero":("INSERT dbo.Trip_Seat VALUES(%s,0,'Z','STANDARD',500)",(s["trip"],),(547,)),
        "seat_81":("INSERT dbo.Trip_Seat VALUES(%s,81,'Z','STANDARD',500)",(s["trip"],),(547,)),
        "duplicate_seat_label":("INSERT dbo.Trip_Seat VALUES(%s,3,'1','STANDARD',500)",(s["trip"],),(2627,2601)),
        "duplicate_segment":("INSERT dbo.Route_Segment VALUES(%s,1,%s,%s,1,1)",(s["route"],*s["terminals"]),(2627,2601)),
        "duplicate_bus_departure":("INSERT dbo.Trip(route_id,bus_id,departure_at,arrival_at) VALUES(%s,%s,%s,%s)",(s["route"],s["bus"],BASE+timedelta(days=2),BASE+timedelta(days=2,hours=3)),(2627,2601)),
    }
    statement,values,codes=cases[case]
    rejected(c,statement,values,codes)


def test_nullable_unique_email_and_duplicate_rejection(sql_seed):
    c=sql_seed["connection"]; email=uuid4().hex+"@example.invalid"
    execute(c,"UPDATE dbo.Passenger SET email=%s WHERE passenger_id=%s",(email,sql_seed["passengers"][0]))
    rejected(c,"UPDATE dbo.Passenger SET email=%s WHERE passenger_id=%s",(email,sql_seed["passengers"][1]),(2601,2627))


def test_default_hold_and_reference(sql_seed):
    s=sql_seed
    with s["connection"].cursor() as cursor:
        cursor.execute("""DECLARE @new TABLE(status varchar(9),created datetime2(3),deadline datetime2(3),reference uniqueidentifier);
            INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare)
            OUTPUT INSERTED.booking_status,INSERTED.created_at,INSERTED.hold_expires_at,INSERTED.booking_reference INTO @new
            VALUES(%s,%s,1,500); SELECT * FROM @new""",(s["passengers"][0],s["trip"]))
        state,created,deadline,reference=cursor.fetchone()
        assert state=="HELD" and timedelta(minutes=14)<deadline-created<timedelta(minutes=16) and reference


def seat_state(seed):
    with seed["connection"].cursor() as cursor:
        cursor.execute("""SELECT CASE b.booking_status WHEN 'HELD' THEN 'HELD'
            WHEN 'CONFIRMED' THEN 'BOOKED' ELSE 'AVAILABLE' END
            FROM dbo.Trip_Seat s LEFT JOIN dbo.Booking b ON b.trip_id=s.trip_id AND b.seat_no=s.seat_no AND b.released_at IS NULL
            WHERE s.trip_id=%s AND s.seat_no=1""",(seed["trip"],))
        return cursor.fetchone()[0]


def test_hold_confirmation_cancel_and_rebooking(sql_seed):
    s=sql_seed; c=s["connection"]
    assert seat_state(s)=="AVAILABLE"
    booking=new_booking(s)
    assert seat_state(s)=="HELD"
    rejected(c,"UPDATE dbo.Booking SET booking_status='CONFIRMED' WHERE booking_id=%s",(booking,))
    with c.cursor() as cursor:
        cursor.execute("SELECT row_version FROM dbo.Booking WHERE booking_id=%s",(booking,)); before=cursor.fetchone()[0]
    execute(c,"""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,created_at,settled_at)
        VALUES(%s,'CHARGE',500,'SCHEMA_TEST',%s,'SUCCEEDED',%s,%s)""",(booking,uuid4().hex,BASE,BASE+timedelta(minutes=1)))
    execute(c,"UPDATE dbo.Booking SET booking_status='CONFIRMED',confirmed_at=%s WHERE booking_id=%s",(BASE+timedelta(minutes=1),booking))
    assert seat_state(s)=="BOOKED"
    with c.cursor() as cursor:
        cursor.execute("SELECT row_version FROM dbo.Booking WHERE booking_id=%s",(booking,)); assert cursor.fetchone()[0]!=before
    rejected(c,"INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare) VALUES(%s,%s,1,500)",(s["passengers"][1],s["trip"]),(2601,2627))
    released=BASE+timedelta(minutes=2)
    execute(c,"UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=%s,released_at=%s WHERE booking_id=%s",(released,released,booking))
    assert seat_state(s)=="AVAILABLE"
    assert new_booking(s)!=booking


def test_elapsed_hold_requires_explicit_release(sql_seed):
    s=sql_seed; c=s["connection"]
    booking=new_booking(s,created=datetime(2000,1,1))
    rejected(c,"INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare) VALUES(%s,%s,1,500)",(s["passengers"][1],s["trip"]),(2601,2627))
    execute(c,"UPDATE dbo.Booking SET booking_status='EXPIRED',released_at=hold_expires_at WHERE booking_id=%s",(booking,))
    assert new_booking(s)!=booking


@pytest.mark.parametrize("update", ["booking_status='CANCELLED'","booking_status='INVALID'","hold_expires_at=created_at","confirmed_at=DATEADD(MINUTE,30,created_at)"])
def test_invalid_booking_lifecycle(sql_seed,update):
    booking=new_booking(sql_seed)
    rejected(sql_seed["connection"],f"UPDATE dbo.Booking SET {update} WHERE booking_id=%s",(booking,))


def test_concurrent_booking_has_exactly_one_winner(sql_seed):
    s=sql_seed
    s["connection"].commit()  # Expose only the synthetic fixture to two independent connections.
    barrier=Barrier(2)
    def claim(passenger):
        with sqlserver_connection(database=application_database()) as connection:
            execute(connection,"SET LOCK_TIMEOUT 8000")
            barrier.wait(timeout=5)
            try:
                booking=new_booking(s,connection=connection,passenger=passenger)
                connection.commit()
                return "created",booking
            except pymssql.DatabaseError as error:
                connection.rollback()
                assert error.args[0] in (2601,2627)
                return "rejected",error.args[0]
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes=list(workers.map(claim,s["passengers"]))
    assert sorted(outcome[0] for outcome in outcomes)==["created","rejected"]


@pytest.mark.parametrize("case", ["zero","negative","kind","status","pending_settled","success_without_event","missing_booking"])
def test_payment_constraints(sql_seed,case):
    s=sql_seed; booking=new_booking(s); c=s["connection"]
    payment=identity(c,"INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider) OUTPUT INSERTED.payment_id VALUES(%s,'CHARGE',500,'SCHEMA_TEST')",(booking,))
    updates={"zero":"amount=0","negative":"amount=-1","kind":"operation_kind='OTHER'",
             "status":"payment_status='UNKNOWN'","pending_settled":"settled_at=created_at",
             "success_without_event":"payment_status='SUCCEEDED',settled_at=created_at",
             "missing_booking":"booking_id=-1"}
    rejected(c,f"UPDATE dbo.Payment SET {updates[case]} WHERE payment_id=%s",(payment,))


def test_charge_refund_and_gateway_idempotency(sql_seed):
    s=sql_seed; c=s["connection"]; booking=new_booking(s); event=uuid4().hex
    statement="""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,created_at,settled_at)
        VALUES(%s,%s,%s,'SCHEMA_TEST',%s,'SUCCEEDED',%s,%s)"""
    execute(c,statement,(booking,'CHARGE',Decimal('500.00'),event,BASE,BASE+timedelta(minutes=1)))
    cancelled=BASE+timedelta(minutes=2)
    execute(c,"UPDATE dbo.Booking SET booking_status='CANCELLED',cancelled_at=%s,released_at=%s WHERE booking_id=%s",(cancelled,cancelled,booking))
    rejected(c,statement,(booking,'REFUND',Decimal('100.00'),event,BASE,BASE+timedelta(minutes=2)),(2601,2627))
    execute(c,statement,(booking,'REFUND',Decimal('100.00'),uuid4().hex,BASE+timedelta(minutes=3),BASE+timedelta(minutes=4)))
    with c.cursor() as cursor:
        cursor.execute("SELECT SUM(CASE operation_kind WHEN 'CHARGE' THEN amount ELSE -amount END) FROM dbo.Payment WHERE booking_id=%s AND payment_status='SUCCEEDED'",(booking,))
        assert cursor.fetchone()[0]==Decimal('400.00')


def test_pending_gateway_nulls_and_payment_history_foreign_key(sql_seed):
    c=sql_seed['connection']; booking=new_booking(sql_seed)
    for _ in range(2):
        execute(c,"INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider) VALUES(%s,'CHARGE',1.00,'SCHEMA_TEST')",(booking,))
    rejected(c,"DELETE dbo.Booking WHERE booking_id=%s",(booking,))


def test_gateway_event_identifiers_are_case_sensitive(sql_seed):
    c=sql_seed['connection']; booking=new_booking(sql_seed); prefix=uuid4().hex
    for suffix in ('A','a'):
        execute(c,"INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id) VALUES(%s,'CHARGE',1.00,'SCHEMA_TEST',%s)",(booking,prefix+suffix))


def test_initialization_preserves_an_existing_sql_row(sql_seed):
    booking=new_booking(sql_seed)
    assert len(initialize_sql()['tables'])==9
    with sql_seed['connection'].cursor() as cursor:
        cursor.execute('SELECT booking_status FROM dbo.Booking WHERE booking_id=%s',(booking,))
        assert cursor.fetchone()[0]=='HELD'


@pytest.fixture
def mongo_probe(sql_seed):
    with mongo_client() as client:
        database=client[os.environ.get('MONGODB_DATABASE','safarlink')]
        inserted=[]
        def document(name,region='Lahore'):
            s=sql_seed; c=s['connection']
            execute(c,'UPDATE dbo.Route SET owner_region=%s WHERE route_id=%s',(region,s['route']))
            booking=s['bookings'][0] if s['bookings'] else new_booking(s)
            with c.cursor() as cursor:
                cursor.execute('SELECT row_version FROM dbo.Booking WHERE booking_id=%s',(booking,)); version=cursor.fetchone()[0].hex()
            common={'_id':uuid4().hex,'region':region,'schema_version':1,'booking_id':booking}
            if name=='Booking_Activity':
                return {**common,'source':'SQL_SERVER','source_version':version,'occurred_at':datetime.now(timezone.utc),
                        'activity_type':'HOLD_CREATED','actor':{'type':'SYSTEM'},'details':{'channel':'API','seat_no':1}}
            if name=='Payment_Event':
                event=uuid4().hex
                payment=identity(c,"""INSERT dbo.Payment(booking_id,operation_kind,amount,gateway_provider,gateway_event_id,payment_status,created_at,settled_at)
                    OUTPUT INSERTED.payment_id VALUES(%s,'CHARGE',500,'SCHEMA_TEST',%s,'SUCCEEDED',%s,%s)""",(booking,event,BASE,BASE+timedelta(minutes=1)))
                with c.cursor() as cursor:
                    cursor.execute('SELECT row_version FROM dbo.Payment WHERE payment_id=%s',(payment,)); version=cursor.fetchone()[0].hex()
                return {**common,'source':'SQL_SERVER','source_version':version,'occurred_at':datetime.now(timezone.utc),
                        'payment_id':payment,'operation_kind':'CHARGE','status':'SUCCEEDED','amount':Decimal128('500.00'),
                        'currency':'PKR','gateway':{'provider':'SCHEMA_TEST','event_id':event,'metadata':{'test':True}}}
            return {**common,'source':'PASSENGER','passenger_id':s['passengers'][0],'trip_id':s['trip'],
                    'created_at':datetime.now(timezone.utc),'revision':1,'rating':4,'text':'Temporary schema verification review',
                    'tags':['PUNCTUAL'],'aspects':{'comfort':4},'moderation':{'status':'PENDING'}}
        def insert(name,doc):
            database[name].insert_one(doc)
            inserted.append((name,{'region':doc['region'],'_id':doc['_id']}))
        try:
            yield client,database,document,insert
        finally:
            for name,key in inserted:
                database[name].delete_one(key)


def shard_names(value):
    if isinstance(value,dict):
        result={value['shardName']} if 'shardName' in value else set()
        for child in value.values(): result |= shard_names(child)
        return result
    if isinstance(value,list):
        result=set()
        for child in value: result |= shard_names(child)
        return result
    return set()


@pytest.mark.parametrize('name',TOPOLOGY['collections'])
@pytest.mark.parametrize('region,expected',[('Lahore','config'),('Islamabad','islamabad_rs'),('Karachi','karachi_rs')])
def test_valid_documents_and_actual_regional_routing(mongo_probe,name,region,expected):
    _,database,document,insert=mongo_probe
    doc=document(name,region); insert(name,doc)
    key={'region':region,'_id':doc['_id']}
    assert database[name].find_one(key) is not None
    plan=database.command('explain',{'find':name,'filter':key},verbosity='queryPlanner')
    assert shard_names(plan)=={expected}


@pytest.mark.parametrize('name',TOPOLOGY['collections'])
def test_duplicate_regional_document_is_rejected(mongo_probe,name):
    _,database,document,insert=mongo_probe
    doc=document(name); insert(name,doc)
    with pytest.raises(DuplicateKeyError): database[name].insert_one(dict(doc))


@pytest.mark.parametrize('name,field,value',[
    ('Booking_Activity','region','Quetta'),('Booking_Activity','booking_id',-1),
    ('Booking_Activity','activity_type','UNKNOWN'),('Booking_Activity','source_version','wrong'),
    ('Booking_Activity','occurred_at','not-a-date'),('Booking_Activity','unknown_field','unexpected'),
    ('Payment_Event','amount',12.25),('Payment_Event','amount',Decimal128('-1.00')),
    ('Payment_Event','currency','USD'),('Payment_Event','status','UNKNOWN'),
    ('Passenger_Review','rating',6),('Passenger_Review','rating',0),
    ('Passenger_Review','rating',4.5),('Passenger_Review','text',''),
    ('Passenger_Review','moderation',{'status':'INVALID'}),
])
def test_mongo_document_validation(mongo_probe,name,field,value):
    _,database,document,_=mongo_probe
    doc=document(name); doc[field]=value
    with pytest.raises(WriteError) as error: database[name].insert_one(doc)
    assert error.value.code==121


@pytest.mark.parametrize('name',TOPOLOGY['collections'])
def test_mongo_required_fields(mongo_probe,name):
    _,database,document,_=mongo_probe
    doc=document(name); del doc['booking_id']
    with pytest.raises(WriteError) as error: database[name].insert_one(doc)
    assert error.value.code==121


def test_mongo_init_preserves_document_and_shard_configuration(mongo_probe):
    client,database,document,insert=mongo_probe
    doc=document('Booking_Activity'); insert('Booking_Activity',doc)
    assert initialize_mongo()['collections']==TOPOLOGY['collections']
    assert database.Booking_Activity.find_one({'region':doc['region'],'_id':doc['_id']}) is not None
    for name in TOPOLOGY['collections']:
        metadata=client.config.collections.find_one({'_id':database.name+'.'+name})
        assert list(metadata['key'].items())==[('region',1),('_id',1)] and metadata['unique'] is True
        options=list(database.list_collections(filter={'name':name}))[0]['options']
        assert options['validationLevel']=='strict' and options['validationAction']=='error'
        assert list(database[name].list_indexes())
        assert client.config.tags.count_documents({'ns':database.name+'.'+name})==3
