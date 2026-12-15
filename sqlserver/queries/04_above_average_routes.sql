-- Non-correlated scalar subquery: the average is independent of the outer route.
WITH RouteRevenue AS (
 SELECT r.route_id,r.route_code,r.owner_region,COUNT_BIG(s.booking_id) bookings,
        COALESCE(SUM(s.net_paid),0) net_revenue
 FROM dbo.Route r LEFT JOIN dbo.vw_BookingPaymentSummary s ON s.route_id=r.route_id AND s.arrival_at<=@as_of
 WHERE @region IS NULL OR r.owner_region=@region
 GROUP BY r.route_id,r.route_code,r.owner_region
)
SELECT route_code,owner_region,bookings,net_revenue,
       CAST((SELECT AVG(net_revenue) FROM RouteRevenue) AS decimal(16,2)) cohort_route_average
FROM RouteRevenue WHERE net_revenue>(SELECT AVG(net_revenue) FROM RouteRevenue)
ORDER BY net_revenue DESC,route_code;
