-- Equivalent day window, retaining time-of-day boundary correctness and NULL exclusion.
SELECT payment_id,booking_id,operation_kind,amount,payment_status,settled_at
FROM dbo.Payment WHERE settled_at>='2025-04-01' AND settled_at<'2025-04-08'
ORDER BY settled_at,payment_id;
