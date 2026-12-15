-- Monthly regional aggregation using a common YEAR/MONTH report predicate.
SELECT r.owner_region,
       SUM(CASE WHEN p.payment_status='SUCCEEDED' AND p.operation_kind='CHARGE' THEN p.amount ELSE 0 END) charges,
       SUM(CASE WHEN p.payment_status='SUCCEEDED' AND p.operation_kind='REFUND' THEN p.amount ELSE 0 END) refunds,
       COUNT_BIG(*) attempts
FROM dbo.Payment p JOIN dbo.Booking b ON b.booking_id=p.booking_id
JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
WHERE p.settled_at>='2025-04-01' AND p.settled_at<'2025-05-01'
GROUP BY r.owner_region ORDER BY r.owner_region;
