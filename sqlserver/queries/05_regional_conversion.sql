-- Separate inventory and money aggregates prevent the seat/payment fan-out trap.
WITH Inventory AS (
 SELECT v.owner_region,SUM(v.capacity) seats,SUM(v.confirmed_seats) confirmed_seats,
        SUM(v.expired_unreleased_holds) unreleased_expired_holds
 FROM dbo.vw_TripAvailability v WHERE v.arrival_at<=@as_of AND (@region IS NULL OR v.owner_region=@region)
 GROUP BY v.owner_region
), Funnel AS (
 SELECT s.owner_region,COUNT_BIG(*) booking_attempts,
    SUM(CASE WHEN s.booking_status='CONFIRMED' THEN 1 ELSE 0 END) confirmed_bookings,
    SUM(CASE WHEN s.booking_status='CANCELLED' THEN 1 ELSE 0 END) cancellations,
    SUM(CASE WHEN s.booking_status='EXPIRED' THEN 1 ELSE 0 END) expirations,
    SUM(s.successful_charges) successful_charges,SUM(s.successful_refunds) successful_refunds,
    SUM(s.net_paid) net_revenue,SUM(s.refundable_balance) refunds_still_due
 FROM dbo.vw_BookingPaymentSummary s WHERE s.arrival_at<=@as_of AND (@region IS NULL OR s.owner_region=@region)
 GROUP BY s.owner_region
)
SELECT f.*,i.seats,i.confirmed_seats,i.unreleased_expired_holds,
    CAST(100.0*f.confirmed_bookings/NULLIF(f.booking_attempts,0) AS decimal(6,2)) confirmation_percent,
    CAST(100.0*i.confirmed_seats/NULLIF(i.seats,0) AS decimal(6,2)) occupancy_percent,
    CASE WHEN f.refunds_still_due>0 THEN 'REFUND_ACTION_REQUIRED' ELSE 'NO_REFUND_BALANCE_DUE' END refund_action
FROM Funnel f JOIN Inventory i ON i.owner_region=f.owner_region ORDER BY f.owner_region;
