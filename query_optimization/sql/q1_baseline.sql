-- Booking detail for an owner's week of completed departures; raw payment join.
SELECT b.booking_id,p.passenger_id,p.full_name,r.route_code,t.departure_at,b.seat_no,b.quoted_fare,
       SUM(CASE WHEN pay.payment_status='SUCCEEDED' THEN
           CASE pay.operation_kind WHEN 'CHARGE' THEN pay.amount ELSE -pay.amount END ELSE 0 END) net_paid
FROM dbo.Booking b JOIN dbo.Passenger p ON p.passenger_id=b.passenger_id
JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
LEFT JOIN dbo.Payment pay ON pay.booking_id=b.booking_id
WHERE r.owner_region='Islamabad' AND b.booking_status='CONFIRMED' AND t.trip_status='COMPLETED'
  AND CAST(t.departure_at AS date) BETWEEN '2025-04-01' AND '2025-04-07'
GROUP BY b.booking_id,p.passenger_id,p.full_name,r.route_code,t.departure_at,b.seat_no,b.quoted_fare
ORDER BY b.booking_id;
