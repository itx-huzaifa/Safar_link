SET NOCOUNT ON;
DECLARE @i int=0,@key bigint,@checksum bigint=0;
WHILE @i<256 BEGIN
 SET @key=CONVERT(bigint,(@i*7919)%120000)+1;
 SELECT @checksum=@checksum+booking_id FROM qp6.HashBooking WHERE booking_id=@key AND hash_bucket=CONVERT(int,@key % 64);
 SET @i=@i+1;
END;
SELECT @i probes,@checksum checksum_sum;
