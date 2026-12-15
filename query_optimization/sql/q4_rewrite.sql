-- Filter first, then bounded ordering; no window calculation is requested.
SELECT TOP(20) booking_id,booking_reference,passenger_id,trip_id,seat_no,quoted_fare,booking_status,
       created_at,hold_expires_at,confirmed_at,cancelled_at,released_at
FROM dbo.Booking WHERE passenger_id=71 ORDER BY created_at DESC,booking_id DESC;
