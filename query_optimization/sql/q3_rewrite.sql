-- Semi-join semantics: existence is sufficient; no per-booking count is needed.
SELECT b.booking_id,b.passenger_id,b.quoted_fare,b.cancelled_at
FROM dbo.Booking b WHERE b.booking_status='CANCELLED'
AND EXISTS (SELECT 1 FROM dbo.Payment p WHERE p.booking_id=b.booking_id
            AND p.operation_kind='REFUND' AND p.payment_status='SUCCEEDED')
ORDER BY b.booking_id;
