-- Seven settlement days for payment auditing; signed monetary meaning is preserved.
SELECT payment_id,booking_id,operation_kind,amount,payment_status,settled_at
FROM dbo.Payment WHERE DATEDIFF(day,CONVERT(date,'2025-04-01'),settled_at) BETWEEN 0 AND 6
ORDER BY settled_at,payment_id;
