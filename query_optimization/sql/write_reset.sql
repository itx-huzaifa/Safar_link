-- Reset just the experimental transition cohort, outside the timed batch.
UPDATE qp6.WriteBooking SET booking_status='HELD',confirmed_at=NULL,cancelled_at=NULL,released_at=NULL
WHERE booking_id BETWEEN 1 AND 20000;
