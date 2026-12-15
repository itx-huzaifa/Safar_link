-- Full remaining successful charges are refundable after a pre-departure cancellation.
-- The cancellation timestamp defines eligibility; a gateway may settle the refund later.
CREATE OR ALTER FUNCTION dbo.fn_RefundableAmount(@booking_id bigint)
RETURNS decimal(12,2)
AS
BEGIN
    DECLARE @status varchar(9),@cancelled datetime2(3),@departure datetime2(3),@balance decimal(38,2);
    SELECT @status=b.booking_status,@cancelled=b.cancelled_at,@departure=t.departure_at
    FROM dbo.Booking b JOIN dbo.Trip t ON t.trip_id=b.trip_id WHERE b.booking_id=@booking_id;
    IF @status IS NULL RETURN NULL;
    IF @status<>'CANCELLED' OR @cancelled>=@departure RETURN 0;
    SELECT @balance=COALESCE(SUM(CASE WHEN payment_status='SUCCEEDED' THEN
        CASE operation_kind WHEN 'CHARGE' THEN amount ELSE -amount END ELSE 0 END),0)
    FROM dbo.Payment WHERE booking_id=@booking_id;
    RETURN CAST(CASE WHEN @balance>0 THEN @balance ELSE 0 END AS decimal(12,2));
END;
GO
