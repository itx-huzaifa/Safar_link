-- Correlated scalar subquery: compare each passenger with their own home region.
WITH PassengerSpend AS (
 SELECT p.passenger_id,p.home_region,COUNT_BIG(s.booking_id) completed_confirmed_bookings,
        COALESCE(SUM(s.net_paid),0) net_spend
 FROM dbo.Passenger p LEFT JOIN dbo.vw_BookingPaymentSummary s ON s.passenger_id=p.passenger_id
     AND s.booking_status='CONFIRMED' AND s.trip_status='COMPLETED' AND s.arrival_at<=@as_of
     AND (@region IS NULL OR s.owner_region=@region)
 GROUP BY p.passenger_id,p.home_region
)
SELECT TOP(20) c.passenger_id,c.home_region,c.completed_confirmed_bookings,c.net_spend,
    CAST((SELECT AVG(peer.net_spend) FROM PassengerSpend peer WHERE peer.home_region=c.home_region) AS decimal(12,2)) home_region_average,
    CASE WHEN c.completed_confirmed_bookings>=50 THEN 'FREQUENT' ELSE 'OCCASIONAL' END travel_tier
FROM PassengerSpend c
WHERE c.net_spend>(SELECT AVG(peer.net_spend) FROM PassengerSpend peer WHERE peer.home_region=c.home_region)
ORDER BY c.net_spend DESC,c.passenger_id;
