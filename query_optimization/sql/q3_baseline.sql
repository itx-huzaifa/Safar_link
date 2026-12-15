-- A cancelled booking with at least one successful refund.
SELECT b.booking_id,b.passenger_id,b.quoted_fare,b.cancelled_at
FROM dbo.Booking b WHERE b.booking_status='CANCELLED'
AND (SELECT COUNT_BIG(*) FROM dbo.Payment p WHERE p.booking_id=b.booking_id
     AND p.operation_kind='REFUND' AND p.payment_status='SUCCEEDED')>0
ORDER BY b.booking_id;
