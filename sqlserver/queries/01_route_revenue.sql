-- Completed-trip cohort: one row per route, with true endpoint terminals.
WITH EndSequence AS (SELECT route_id,MAX(segment_no) last_segment FROM dbo.Route_Segment GROUP BY route_id),
TripMoney AS (
    SELECT trip_id,SUM(successful_charges) charges,SUM(successful_refunds) refunds,SUM(net_paid) net_revenue,
           COUNT_BIG(*) bookings FROM dbo.vw_BookingPaymentSummary GROUP BY trip_id
)
SELECT r.route_code,r.owner_region,origin.terminal_name origin_terminal,destination.terminal_name destination_terminal,
       COUNT_BIG(*) completed_trips,COUNT(DISTINCT bus.bus_id) buses,
       SUM(v.capacity) seats,SUM(v.confirmed_seats) confirmed_seats,
       CAST(100.0*SUM(v.confirmed_seats)/NULLIF(SUM(v.capacity),0) AS decimal(6,2)) occupancy_percent,
       SUM(COALESCE(m.bookings,0)) booking_attempts,SUM(COALESCE(m.charges,0)) successful_charges,
       SUM(COALESCE(m.refunds,0)) refunded,SUM(COALESCE(m.net_revenue,0)) net_revenue
FROM dbo.Route r JOIN dbo.Trip t ON t.route_id=r.route_id JOIN dbo.Bus bus ON bus.bus_id=t.bus_id
JOIN dbo.vw_TripAvailability v ON v.trip_id=t.trip_id LEFT JOIN TripMoney m ON m.trip_id=t.trip_id
JOIN dbo.Route_Segment first_leg ON first_leg.route_id=r.route_id AND first_leg.segment_no=1
JOIN EndSequence e ON e.route_id=r.route_id
JOIN dbo.Route_Segment last_leg ON last_leg.route_id=r.route_id AND last_leg.segment_no=e.last_segment
JOIN dbo.Terminal origin ON origin.terminal_id=first_leg.from_terminal_id
JOIN dbo.Terminal destination ON destination.terminal_id=last_leg.to_terminal_id
WHERE t.trip_status='COMPLETED' AND t.arrival_at<=@as_of AND (@region IS NULL OR r.owner_region=@region)
GROUP BY r.route_code,r.owner_region,origin.terminal_name,destination.terminal_name
ORDER BY net_revenue DESC,r.route_code;
