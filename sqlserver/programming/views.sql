-- Aggregate payments before joining bookings; otherwise multiple attempts inflate fares.
CREATE OR ALTER VIEW dbo.vw_BookingPaymentSummary
AS
WITH Money AS (
    SELECT booking_id,
        SUM(CASE WHEN operation_kind='CHARGE' AND payment_status='SUCCEEDED' THEN amount ELSE 0 END) successful_charges,
        SUM(CASE WHEN operation_kind='REFUND' AND payment_status='SUCCEEDED' THEN amount ELSE 0 END) successful_refunds,
        SUM(CASE WHEN payment_status='PENDING' THEN 1 ELSE 0 END) pending_attempts,
        SUM(CASE WHEN payment_status IN ('FAILED','CANCELLED') THEN 1 ELSE 0 END) unsuccessful_attempts
    FROM dbo.Payment GROUP BY booking_id
), Summary AS (
    SELECT b.booking_id,b.booking_reference,b.passenger_id,b.trip_id,b.seat_no,
        b.booking_status,b.quoted_fare,b.created_at,b.hold_expires_at,b.confirmed_at,b.cancelled_at,b.released_at,
        t.route_id,t.departure_at,t.arrival_at,t.trip_status,r.owner_region,
        CAST(COALESCE(m.successful_charges,0) AS decimal(12,2)) successful_charges,
        CAST(COALESCE(m.successful_refunds,0) AS decimal(12,2)) successful_refunds,
        CAST(COALESCE(m.successful_charges,0)-COALESCE(m.successful_refunds,0) AS decimal(12,2)) net_paid,
        COALESCE(m.pending_attempts,0) pending_attempts,COALESCE(m.unsuccessful_attempts,0) unsuccessful_attempts
    FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id
    JOIN dbo.Route r ON r.route_id=t.route_id LEFT JOIN Money m ON m.booking_id=b.booking_id
)
SELECT *,
    CAST(CASE WHEN booking_status='CANCELLED' AND cancelled_at<departure_at AND net_paid>0
        THEN net_paid ELSE 0 END AS decimal(12,2)) refundable_balance,
    CASE WHEN booking_status='CANCELLED' AND cancelled_at<departure_at AND net_paid>0 THEN 'REFUND_DUE'
         WHEN successful_charges>0 AND net_paid=0 THEN 'REFUNDED'
         WHEN net_paid=quoted_fare AND successful_charges>0 THEN 'PAID'
         WHEN net_paid>0 THEN 'PARTIAL'
         WHEN pending_attempts>0 THEN 'PENDING' ELSE 'UNPAID' END payment_summary
FROM Summary;
GO
CREATE OR ALTER VIEW dbo.vw_TripAvailability
AS
WITH Inventory AS (
    SELECT t.trip_id,COUNT(s.seat_no) capacity,
        SUM(CASE WHEN b.booking_status='CONFIRMED' THEN 1 ELSE 0 END) confirmed_seats,
        SUM(CASE WHEN b.booking_status='HELD' AND b.hold_expires_at>SYSUTCDATETIME() THEN 1 ELSE 0 END) held_seats,
        SUM(CASE WHEN b.booking_status='HELD' AND b.hold_expires_at<=SYSUTCDATETIME() THEN 1 ELSE 0 END) expired_unreleased_holds,
        SUM(CASE WHEN b.booking_id IS NOT NULL THEN 1 ELSE 0 END) allocated_seats
    FROM dbo.Trip t LEFT JOIN dbo.Trip_Seat s ON s.trip_id=t.trip_id
    LEFT JOIN dbo.Booking b ON b.trip_id=s.trip_id AND b.seat_no=s.seat_no AND b.released_at IS NULL
    GROUP BY t.trip_id
)
SELECT t.trip_id,t.route_id,t.bus_id,t.departure_at,t.arrival_at,t.trip_status,r.owner_region,
    i.capacity,i.confirmed_seats,i.held_seats,i.expired_unreleased_holds,i.allocated_seats,
    i.capacity-i.allocated_seats available_inventory_seats,
    CASE WHEN t.trip_status IN ('SCHEDULED','BOARDING') AND t.departure_at>SYSUTCDATETIME()
         AND bus.operational_status='ACTIVE' AND r.route_status='ACTIVE'
         THEN i.capacity-i.allocated_seats ELSE 0 END saleable_seats,
    CAST(COALESCE(100.0*i.confirmed_seats/NULLIF(i.capacity,0),0) AS decimal(6,2)) confirmed_occupancy_percent,
    CAST(COALESCE(100.0*i.allocated_seats/NULLIF(i.capacity,0),0) AS decimal(6,2)) allocation_percent
FROM dbo.Trip t JOIN Inventory i ON i.trip_id=t.trip_id
JOIN dbo.Route r ON r.route_id=t.route_id JOIN dbo.Bus bus ON bus.bus_id=t.bus_id;
GO
