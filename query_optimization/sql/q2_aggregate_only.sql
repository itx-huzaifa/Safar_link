-- Early booking-level aggregation only; retains the original YEAR/MONTH predicate.
WITH MonthlyBooking AS (
 SELECT booking_id,
    SUM(CASE WHEN payment_status='SUCCEEDED' AND operation_kind='CHARGE' THEN amount ELSE 0 END) charges,
    SUM(CASE WHEN payment_status='SUCCEEDED' AND operation_kind='REFUND' THEN amount ELSE 0 END) refunds,
    COUNT_BIG(*) attempts
 FROM dbo.Payment WHERE YEAR(settled_at)=2025 AND MONTH(settled_at)=4 GROUP BY booking_id
)
SELECT r.owner_region,SUM(m.charges) charges,SUM(m.refunds) refunds,SUM(m.attempts) attempts
FROM MonthlyBooking m JOIN dbo.Booking b ON b.booking_id=m.booking_id
JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
GROUP BY r.owner_region ORDER BY r.owner_region;
