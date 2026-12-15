-- RECOMPILE is applied identically before/after to isolate the histogram effect,
-- not to force a physical operator or cache flushing.
SELECT booking_id,passenger_id,quoted_fare,created_at
FROM qp6.StatisticsBooking WHERE passenger_id=71 ORDER BY booking_id
OPTION(RECOMPILE);
