-- Same seed-data payload, isolated from business triggers and foreign keys.
SELECT booking_id,booking_reference,passenger_id,trip_id,seat_no,quoted_fare,booking_status,
       created_at,hold_expires_at,confirmed_at,cancelled_at,released_at
INTO qp6.WriteBooking FROM dbo.Booking;
CREATE UNIQUE CLUSTERED INDEX CX_P6_WriteBooking ON qp6.WriteBooking(booking_id);
