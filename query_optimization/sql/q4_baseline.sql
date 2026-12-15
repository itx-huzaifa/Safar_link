-- Window-based latest-ticket search, with deterministic tie-breaking.
WITH Ranked AS (
 SELECT booking_id,booking_reference,passenger_id,trip_id,seat_no,quoted_fare,booking_status,
        created_at,hold_expires_at,confirmed_at,cancelled_at,released_at,
        ROW_NUMBER() OVER(PARTITION BY passenger_id ORDER BY created_at DESC,booking_id DESC) rn
 FROM dbo.Booking
)
SELECT booking_id,booking_reference,passenger_id,trip_id,seat_no,quoted_fare,booking_status,
       created_at,hold_expires_at,confirmed_at,cancelled_at,released_at
FROM Ranked WHERE passenger_id=71 AND rn<=20 ORDER BY created_at DESC,booking_id DESC;
