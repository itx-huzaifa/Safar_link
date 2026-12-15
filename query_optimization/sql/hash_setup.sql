-- Hash routing h(id)=id mod 64, then SQL Server partitions the hash output.
-- This is a partitioned heap, NOT a SQL Server memory-optimized hash index.
CREATE PARTITION FUNCTION PF_P6_HashBucket(int) AS RANGE RIGHT FOR VALUES
 (1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32,
  33,34,35,36,37,38,39,40,41,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,61,62,63);
CREATE PARTITION SCHEME PS_P6_HashBucket AS PARTITION PF_P6_HashBucket ALL TO ([PRIMARY]);
CREATE TABLE qp6.HashBooking(
 booking_id bigint NOT NULL,passenger_id bigint NOT NULL,trip_id bigint NOT NULL,
 quoted_fare decimal(12,2) NOT NULL,booking_status varchar(9) NOT NULL,created_at datetime2(3) NOT NULL,
 hash_bucket AS CONVERT(int,booking_id % 64) PERSISTED
) ON PS_P6_HashBucket(hash_bucket);
INSERT qp6.HashBooking(booking_id,passenger_id,trip_id,quoted_fare,booking_status,created_at)
 SELECT booking_id,passenger_id,trip_id,quoted_fare,booking_status,created_at FROM dbo.Booking;
SELECT booking_id,passenger_id,trip_id,quoted_fare,booking_status,created_at
 INTO qp6.TreeBooking FROM dbo.Booking;
CREATE UNIQUE NONCLUSTERED INDEX IX_P6_Lab_Equality ON qp6.TreeBooking(booking_id)
 INCLUDE(passenger_id,trip_id,quoted_fare,booking_status,created_at);
