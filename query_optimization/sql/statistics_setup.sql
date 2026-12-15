CREATE TABLE qp6.StatisticsBooking(
    booking_id bigint NOT NULL PRIMARY KEY CLUSTERED,passenger_id bigint NOT NULL,
    quoted_fare decimal(12,2) NOT NULL,created_at datetime2(3) NOT NULL
);
INSERT qp6.StatisticsBooking SELECT booking_id,passenger_id,quoted_fare,created_at FROM dbo.Booking;
CREATE NONCLUSTERED INDEX IX_P6_Lab_Passenger ON qp6.StatisticsBooking(passenger_id);
UPDATE STATISTICS qp6.StatisticsBooking IX_P6_Lab_Passenger WITH FULLSCAN,NORECOMPUTE;
