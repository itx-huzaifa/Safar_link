CREATE OR ALTER PROCEDURE dbo.usp_HoldSeat
    @passenger_id bigint,@trip_id bigint,@seat_no smallint,@hold_minutes int=15
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @entry int=@@TRANCOUNT,@now datetime2(3),@fare decimal(12,2),@departure datetime2(3),
            @trip_status varchar(10),@bus_status varchar(12),@route_status varchar(8),
            @active_id bigint,@active_status varchar(9),@deadline datetime2(3),@booking_id bigint;
    BEGIN TRY
        IF @entry=0 BEGIN TRANSACTION; ELSE SAVE TRANSACTION HoldSeatSave;
        IF @hold_minutes IS NULL OR @hold_minutes NOT BETWEEN 1 AND 15
            THROW 51010,'Hold duration must be between one and fifteen minutes.',1;
        IF NOT EXISTS(SELECT 1 FROM dbo.Passenger WITH(HOLDLOCK) WHERE passenger_id=@passenger_id)
            THROW 51011,'Passenger does not exist.',1;
        -- Lock the inventory key before inspecting or reclaiming its active claim.
        SELECT @fare=s.list_fare FROM dbo.Trip_Seat s WITH(UPDLOCK,HOLDLOCK)
        WHERE s.trip_id=@trip_id AND s.seat_no=@seat_no;
        IF @fare IS NULL THROW 51012,'Seat does not exist for this trip.',1;
        SELECT @departure=t.departure_at,@trip_status=t.trip_status,@bus_status=b.operational_status,@route_status=r.route_status
        FROM dbo.Trip t WITH(HOLDLOCK) JOIN dbo.Bus b WITH(HOLDLOCK) ON b.bus_id=t.bus_id
        JOIN dbo.Route r WITH(HOLDLOCK) ON r.route_id=t.route_id WHERE t.trip_id=@trip_id;
        SET @now=SYSUTCDATETIME();
        IF @departure<=@now OR @trip_status NOT IN ('SCHEDULED','BOARDING') OR @bus_status<>'ACTIVE' OR @route_status<>'ACTIVE'
            THROW 51013,'Trip, route or bus is not accepting reservations.',1;
        IF @fare<=0 THROW 51014,'Paid booking procedures require a positive fare.',1;
        SELECT @active_id=booking_id,@active_status=booking_status,@deadline=hold_expires_at
        FROM dbo.Booking WITH(UPDLOCK,HOLDLOCK,INDEX(UX_Booking_ActiveSeat))
        WHERE trip_id=@trip_id AND seat_no=@seat_no AND released_at IS NULL;
        SET @now=SYSUTCDATETIME();
        IF @active_id IS NOT NULL AND @active_status='HELD' AND @deadline<=@now
        BEGIN
            UPDATE dbo.Booking SET booking_status='EXPIRED',released_at=@now WHERE booking_id=@active_id;
            SET @active_id=NULL;
        END;
        IF @active_id IS NOT NULL THROW 51015,'Seat already has an active allocation.',1;
        INSERT dbo.Booking(passenger_id,trip_id,seat_no,quoted_fare,created_at,hold_expires_at)
        VALUES(@passenger_id,@trip_id,@seat_no,@fare,@now,DATEADD(minute,@hold_minutes,@now));
        SET @booking_id=CONVERT(bigint,SCOPE_IDENTITY());
        IF @entry=0 COMMIT TRANSACTION;
        SELECT booking_id,booking_reference,booking_status,quoted_fare,created_at,hold_expires_at
        FROM dbo.Booking WHERE booking_id=@booking_id;
    END TRY
    BEGIN CATCH
        IF @entry=0 AND XACT_STATE()<>0 ROLLBACK TRANSACTION;
        ELSE IF @entry>0 AND XACT_STATE()=1 ROLLBACK TRANSACTION HoldSeatSave;
        THROW;
    END CATCH;
END;
GO
CREATE OR ALTER PROCEDURE dbo.usp_ConfirmBooking
    @booking_id bigint,@gateway_provider varchar(128),@gateway_event_id varchar(512),
    @amount decimal(12,2),@simulate_success bit=1
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @entry int=@@TRANCOUNT,@now datetime2(3),@status varchar(9),@fare decimal(12,2),
            @deadline datetime2(3),@trip_id bigint,@payment_id bigint,@existing_booking bigint,
            @existing_amount decimal(12,2),@kind varchar(6),@payment_status varchar(9),@lock_result int,
            @resource nvarchar(255),@departure datetime2(3),@trip_status varchar(10),@bus_status varchar(12),@route_status varchar(8);
    BEGIN TRY
        IF @entry=0 BEGIN TRANSACTION; ELSE SAVE TRANSACTION ConfirmBookingSave;
        IF @gateway_provider IS NULL OR LEN(@gateway_provider) NOT BETWEEN 1 AND 32
           OR DATALENGTH(@gateway_provider)<>DATALENGTH(LTRIM(RTRIM(@gateway_provider)))
           OR @gateway_event_id IS NULL OR LEN(@gateway_event_id) NOT BETWEEN 1 AND 128
           OR DATALENGTH(@gateway_event_id)<>DATALENGTH(LTRIM(RTRIM(@gateway_event_id)))
           OR @amount IS NULL OR @amount<=0 OR @simulate_success IS NULL
            THROW 51020,'Provide positive amount and nonblank, unpadded gateway identifiers within their limits.',1;
        SELECT @status=booking_status,@fare=quoted_fare,@deadline=hold_expires_at,@trip_id=trip_id
        FROM dbo.Booking WITH(UPDLOCK,HOLDLOCK) WHERE booking_id=@booking_id;
        IF @status IS NULL THROW 51021,'Booking does not exist.',1;
        -- Provider/event key is unique across all bookings, including concurrent requests.
        SET @resource=N'SafarLink:gateway:'+CONVERT(nvarchar(32),@gateway_provider)+N':'+CONVERT(nvarchar(128),@gateway_event_id);
        EXEC @lock_result=sys.sp_getapplock @Resource=@resource,@LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=10000;
        IF @lock_result<0 THROW 51022,'Could not acquire gateway idempotency lock; retry the same event.',1;
        SELECT @payment_id=payment_id,@existing_booking=booking_id,@existing_amount=amount,
               @kind=operation_kind,@payment_status=payment_status
        FROM dbo.Payment WHERE gateway_provider=@gateway_provider AND gateway_event_id=@gateway_event_id;
        IF @payment_id IS NOT NULL
        BEGIN
            IF @existing_booking<>@booking_id OR @existing_amount<>@amount OR @kind<>'CHARGE' OR @payment_status<>'SUCCEEDED'
                THROW 51023,'Gateway event is already bound to a different financial operation.',1;
            IF @entry=0 COMMIT TRANSACTION;
            SELECT @booking_id booking_id,@payment_id payment_id,@status booking_status,CAST(1 AS bit) already_processed;
            RETURN;
        END;
        SET @now=SYSUTCDATETIME();
        IF @status<>'HELD' THROW 51024,'Only an active hold can be confirmed with a new payment event.',1;
        IF @deadline<=@now THROW 51025,'Hold has expired; no payment was recorded.',1;
        IF @amount<>@fare THROW 51026,'Payment must equal the agreed booking fare.',1;
        SELECT @departure=t.departure_at,@trip_status=t.trip_status,@bus_status=b.operational_status,@route_status=r.route_status
        FROM dbo.Trip t WITH(HOLDLOCK) JOIN dbo.Bus b WITH(HOLDLOCK) ON b.bus_id=t.bus_id
        JOIN dbo.Route r WITH(HOLDLOCK) ON r.route_id=t.route_id WHERE t.trip_id=@trip_id;
        -- Re-sample after any blocking trip/bus/route read.
        SET @now=SYSUTCDATETIME();
        IF @deadline<=@now THROW 51025,'Hold has expired; no payment was recorded.',1;
        IF @departure<=@now OR @trip_status NOT IN ('SCHEDULED','BOARDING') OR @bus_status<>'ACTIVE' OR @route_status<>'ACTIVE'
            THROW 51027,'Trip, route or bus is no longer accepting reservations.',1;
        INSERT dbo.Payment(booking_id,operation_kind,amount,payment_status,gateway_provider,gateway_event_id,created_at)
        VALUES(@booking_id,'CHARGE',@amount,'PENDING',@gateway_provider,@gateway_event_id,@now);
        SET @payment_id=CONVERT(bigint,SCOPE_IDENTITY());
        IF @simulate_success=0 THROW 51028,'Simulated payment declined; confirmation and pending attempt are rolled back.',1;
        UPDATE dbo.Payment SET payment_status='SUCCEEDED',settled_at=@now WHERE payment_id=@payment_id;
        UPDATE dbo.Booking SET booking_status='CONFIRMED',confirmed_at=@now WHERE booking_id=@booking_id;
        IF @entry=0 COMMIT TRANSACTION;
        SELECT @booking_id booking_id,@payment_id payment_id,CAST('CONFIRMED' AS varchar(9)) booking_status,CAST(0 AS bit) already_processed;
    END TRY
    BEGIN CATCH
        IF @entry=0 AND XACT_STATE()<>0 ROLLBACK TRANSACTION;
        ELSE IF @entry>0 AND XACT_STATE()=1 ROLLBACK TRANSACTION ConfirmBookingSave;
        THROW;
    END CATCH;
END;
GO
