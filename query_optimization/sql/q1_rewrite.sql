-- Half-open date bounds plus payment aggregation before the wide result join.
SELECT b.booking_id,p.passenger_id,p.full_name,r.route_code,t.departure_at,b.seat_no,b.quoted_fare,
       COALESCE(m.net_paid,CONVERT(decimal(38,2),0)) net_paid
FROM dbo.Booking b JOIN dbo.Passenger p ON p.passenger_id=b.passenger_id
JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
OUTER APPLY (SELECT SUM(CASE pay.operation_kind WHEN 'CHARGE' THEN pay.amount ELSE -pay.amount END) net_paid
             FROM dbo.Payment pay WHERE pay.booking_id=b.booking_id AND pay.payment_status='SUCCEEDED') m
WHERE r.owner_region='Islamabad' AND b.booking_status='CONFIRMED' AND t.trip_status='COMPLETED'
  AND t.departure_at>='2025-04-01' AND t.departure_at<'2025-04-08'
ORDER BY b.booking_id;
