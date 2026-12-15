-- Cash reporting uses settlement time, not trip departure time.
WITH Monthly AS (
 SELECT r.owner_region,DATEFROMPARTS(YEAR(p.settled_at),MONTH(p.settled_at),1) settlement_month,
    SUM(CASE WHEN p.payment_status='SUCCEEDED' AND p.operation_kind='CHARGE' THEN p.amount ELSE 0 END) charged,
    SUM(CASE WHEN p.payment_status='SUCCEEDED' AND p.operation_kind='REFUND' THEN p.amount ELSE 0 END) refunded,
    SUM(CASE WHEN p.payment_status='SUCCEEDED' THEN 1 ELSE 0 END) successful_operations,
    SUM(CASE WHEN p.payment_status IN ('FAILED','CANCELLED') THEN 1 ELSE 0 END) unsuccessful_operations
 FROM dbo.Payment p JOIN dbo.Booking b ON b.booking_id=p.booking_id
 JOIN dbo.Trip t ON t.trip_id=b.trip_id JOIN dbo.Route r ON r.route_id=t.route_id
 WHERE p.settled_at<=@as_of AND (@region IS NULL OR r.owner_region=@region)
 GROUP BY r.owner_region,DATEFROMPARTS(YEAR(p.settled_at),MONTH(p.settled_at),1)
)
SELECT *,charged-refunded net_cash,
       CASE WHEN charged-refunded>0 THEN 'POSITIVE' WHEN charged-refunded=0 THEN 'ZERO' ELSE 'NEGATIVE' END cash_position,
       CAST(100.0*refunded/NULLIF(charged,0) AS decimal(8,2)) refund_to_charge_percent
FROM Monthly ORDER BY settlement_month,owner_region;
