CREATE OR ALTER TRIGGER dbo.tr_Booking_StatusGuard ON dbo.Booking
AFTER INSERT,UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS(SELECT 1 FROM inserted) RETURN;
    IF EXISTS(SELECT 1 FROM inserted i LEFT JOIN deleted d ON d.booking_id=i.booking_id
              WHERE d.booking_id IS NULL AND i.booking_status<>'HELD')
        THROW 51040,'New bookings must enter as HELD; load historical datasets before installing programming objects.',1;
    IF EXISTS(SELECT 1 FROM inserted i JOIN deleted d ON d.booking_id=i.booking_id
        WHERE NOT(i.booking_status=d.booking_status
            OR (d.booking_status='HELD' AND i.booking_status IN ('CONFIRMED','CANCELLED','EXPIRED'))
            OR (d.booking_status='CONFIRMED' AND i.booking_status='CANCELLED')))
        THROW 51041,'Invalid booking status transition.',1;
    IF EXISTS(SELECT 1 FROM inserted i JOIN deleted d ON d.booking_id=i.booking_id
        WHERE EXISTS(SELECT i.booking_reference,i.passenger_id,i.trip_id,i.seat_no,i.quoted_fare,i.created_at,i.hold_expires_at
                     EXCEPT SELECT d.booking_reference,d.passenger_id,d.trip_id,d.seat_no,d.quoted_fare,d.created_at,d.hold_expires_at))
        THROW 51042,'Booking identity, seat, fare and hold contract are immutable.',1;
    IF EXISTS(SELECT 1 FROM inserted i JOIN deleted d ON d.booking_id=i.booking_id
        WHERE (i.booking_status=d.booking_status AND EXISTS(
                SELECT i.confirmed_at,i.cancelled_at,i.released_at EXCEPT SELECT d.confirmed_at,d.cancelled_at,d.released_at))
           OR (d.confirmed_at IS NOT NULL AND (i.confirmed_at IS NULL OR i.confirmed_at<>d.confirmed_at))
           OR (d.confirmed_at IS NULL AND i.confirmed_at IS NOT NULL AND i.booking_status<>'CONFIRMED'))
        THROW 51043,'Lifecycle timestamps must describe the actual transition and preserve prior confirmation.',1;
    IF EXISTS(SELECT 1 FROM inserted i JOIN deleted d ON d.booking_id=i.booking_id
        OUTER APPLY(SELECT SUM(CASE WHEN p.payment_status='SUCCEEDED' THEN
                    CASE p.operation_kind WHEN 'CHARGE' THEN p.amount ELSE -p.amount END ELSE 0 END) net_paid,
                           MAX(CASE WHEN p.operation_kind='CHARGE' AND p.payment_status='SUCCEEDED' THEN p.settled_at END) last_charge
                    FROM dbo.Payment p WITH(READCOMMITTEDLOCK) WHERE p.booking_id=i.booking_id) m
        WHERE (i.booking_status='CONFIRMED' AND d.booking_status='HELD'
               AND (COALESCE(m.net_paid,0)<>i.quoted_fare OR i.quoted_fare<=0 OR m.last_charge>i.confirmed_at))
           OR (i.booking_status='EXPIRED' AND d.booking_status='HELD' AND COALESCE(m.net_paid,0)>0))
        THROW 51044,'Confirmation needs full successful payment; a funded hold cannot expire.',1;
END;
GO
CREATE OR ALTER TRIGGER dbo.tr_Payment_FinancialGuard ON dbo.Payment
AFTER INSERT,UPDATE,DELETE
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS(SELECT 1 FROM inserted) AND NOT EXISTS(SELECT 1 FROM deleted) RETURN;
    -- The parent is the serialization point even when two different payment rows
    -- affect one booking. Procedures take this lock before changing Payment.
    DECLARE @parents bigint;
    ;WITH Affected AS (SELECT booking_id FROM inserted UNION SELECT booking_id FROM deleted)
    SELECT @parents=SUM(CONVERT(bigint,LEN(b.booking_status))) FROM dbo.Booking b WITH(UPDLOCK,HOLDLOCK)
    JOIN Affected a ON a.booking_id=b.booking_id;
    IF EXISTS(SELECT 1 FROM inserted i JOIN deleted d ON i.payment_id=d.payment_id
        WHERE EXISTS(SELECT i.booking_id,i.operation_kind,i.amount,i.gateway_provider,i.created_at
                     EXCEPT SELECT d.booking_id,d.operation_kind,d.amount,d.gateway_provider,d.created_at)
           OR (d.gateway_event_id IS NOT NULL AND EXISTS(SELECT i.gateway_event_id EXCEPT SELECT d.gateway_event_id))
           OR (d.payment_status<>'PENDING' AND EXISTS(
               SELECT i.payment_status,i.settled_at,i.failure_code EXCEPT SELECT d.payment_status,d.settled_at,d.failure_code)))
        THROW 51050,'Payment identity and operation are immutable; terminal attempts cannot be rewritten.',1;
    IF EXISTS(SELECT 1 FROM inserted i LEFT JOIN deleted d ON d.payment_id=i.payment_id
        JOIN dbo.Booking b ON b.booking_id=i.booking_id
        JOIN dbo.Trip t ON t.trip_id=b.trip_id
        WHERE i.payment_status='SUCCEEDED' AND (d.payment_id IS NULL OR d.payment_status<>'SUCCEEDED') AND (
            i.created_at<b.created_at
            OR (i.operation_kind='CHARGE' AND b.booking_status NOT IN ('HELD','CONFIRMED'))
            OR (i.operation_kind='REFUND' AND (b.booking_status<>'CANCELLED'
                OR b.cancelled_at>=t.departure_at OR i.created_at<b.cancelled_at))))
        THROW 51051,'Successful charges require a live allocation; refunds require a pre-departure cancellation.',1;
    IF EXISTS(
        SELECT 1 FROM dbo.Booking b
        JOIN (SELECT booking_id FROM inserted UNION SELECT booking_id FROM deleted) a ON a.booking_id=b.booking_id
        OUTER APPLY(SELECT
            COALESCE(SUM(CASE WHEN p.operation_kind='CHARGE' AND p.payment_status='SUCCEEDED' THEN p.amount ELSE 0 END),0) charges,
            COALESCE(SUM(CASE WHEN p.operation_kind='REFUND' AND p.payment_status='SUCCEEDED' THEN p.amount ELSE 0 END),0) refunds
            FROM dbo.Payment p WITH(READCOMMITTEDLOCK) WHERE p.booking_id=b.booking_id) m
        WHERE m.charges>b.quoted_fare OR m.refunds>m.charges
           OR (b.booking_status='CONFIRMED' AND m.charges-m.refunds<>b.quoted_fare))
        THROW 51052,'Financial totals violate the fare, refund cap or confirmed-booking balance.',1;
END;
GO
