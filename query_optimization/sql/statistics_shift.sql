-- Controlled skew only in a lab copy; the original 120,000 bookings are untouched.
UPDATE qp6.StatisticsBooking SET passenger_id=71 WHERE booking_id BETWEEN 1 AND 20000;
