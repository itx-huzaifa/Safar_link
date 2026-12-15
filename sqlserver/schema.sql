-- SafarLink schema v1. All DATETIME2 values are UTC; all money is PKR.
-- Only primary/candidate keys and correctness indexes are created here.
SET XACT_ABORT ON;
GO
IF OBJECT_ID(N'dbo.Passenger', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Passenger (
        passenger_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Passenger PRIMARY KEY,
        full_name NVARCHAR(120) NOT NULL,
        email NVARCHAR(254) NULL,
        phone VARCHAR(20) NOT NULL,
        home_region VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL,
        created_at DATETIME2(3) NOT NULL CONSTRAINT DF_Passenger_Created DEFAULT SYSUTCDATETIME(),
        CONSTRAINT CK_Passenger_Name CHECK (LEN(LTRIM(RTRIM(full_name))) > 0),
        CONSTRAINT CK_Passenger_Email CHECK (email IS NULL OR email LIKE N'%_@_%._%'),
        CONSTRAINT CK_Passenger_Phone CHECK (LEN(phone) BETWEEN 8 AND 16 AND LEFT(phone,1) = '+' AND SUBSTRING(phone,2,19) NOT LIKE '%[^0-9]%'),
        CONSTRAINT CK_Passenger_Region CHECK (home_region IN ('Lahore','Islamabad','Karachi'))
    );
END;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.Passenger') AND name = 'UX_Passenger_Email')
    CREATE UNIQUE INDEX UX_Passenger_Email ON dbo.Passenger(email) WHERE email IS NOT NULL;
GO
IF OBJECT_ID(N'dbo.Bus', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Bus (
        bus_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Bus PRIMARY KEY,
        registration_no VARCHAR(24) NOT NULL CONSTRAINT UQ_Bus_Registration UNIQUE,
        vehicle_label NVARCHAR(100) NOT NULL,
        service_class VARCHAR(12) COLLATE Latin1_General_100_BIN2 NOT NULL,
        home_region VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL,
        operational_status VARCHAR(12) COLLATE Latin1_General_100_BIN2 NOT NULL CONSTRAINT DF_Bus_Status DEFAULT 'ACTIVE',
        CONSTRAINT CK_Bus_Registration CHECK (LEN(LTRIM(RTRIM(registration_no))) > 0),
        CONSTRAINT CK_Bus_Label CHECK (LEN(LTRIM(RTRIM(vehicle_label))) > 0),
        CONSTRAINT CK_Bus_Class CHECK (service_class IN ('STANDARD','EXECUTIVE','SLEEPER')),
        CONSTRAINT CK_Bus_Region CHECK (home_region IN ('Lahore','Islamabad','Karachi')),
        CONSTRAINT CK_Bus_Status CHECK (operational_status IN ('ACTIVE','MAINTENANCE','RETIRED'))
    );
END;
GO
IF OBJECT_ID(N'dbo.Terminal', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Terminal (
        terminal_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Terminal PRIMARY KEY,
        terminal_code VARCHAR(24) NOT NULL CONSTRAINT UQ_Terminal_Code UNIQUE,
        terminal_name NVARCHAR(120) NOT NULL,
        region VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL,
        address NVARCHAR(300) NOT NULL,
        CONSTRAINT CK_Terminal_Code CHECK (LEN(LTRIM(RTRIM(terminal_code))) > 0),
        CONSTRAINT CK_Terminal_Name CHECK (LEN(LTRIM(RTRIM(terminal_name))) > 0),
        CONSTRAINT CK_Terminal_Address CHECK (LEN(LTRIM(RTRIM(address))) > 0),
        CONSTRAINT CK_Terminal_Region CHECK (region IN ('Lahore','Islamabad','Karachi'))
    );
END;
GO
IF OBJECT_ID(N'dbo.Route', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Route (
        route_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Route PRIMARY KEY,
        route_code VARCHAR(24) NOT NULL CONSTRAINT UQ_Route_Code UNIQUE,
        route_name NVARCHAR(120) NOT NULL,
        owner_region VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL,
        route_status VARCHAR(8) COLLATE Latin1_General_100_BIN2 NOT NULL CONSTRAINT DF_Route_Status DEFAULT 'DRAFT',
        CONSTRAINT CK_Route_Code CHECK (LEN(LTRIM(RTRIM(route_code))) > 0),
        CONSTRAINT CK_Route_Name CHECK (LEN(LTRIM(RTRIM(route_name))) > 0),
        CONSTRAINT CK_Route_Region CHECK (owner_region IN ('Lahore','Islamabad','Karachi')),
        CONSTRAINT CK_Route_Status CHECK (route_status IN ('DRAFT','ACTIVE','RETIRED'))
    );
END;
GO
IF OBJECT_ID(N'dbo.Route_Segment', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Route_Segment (
        route_id BIGINT NOT NULL,
        segment_no SMALLINT NOT NULL,
        from_terminal_id BIGINT NOT NULL,
        to_terminal_id BIGINT NOT NULL,
        distance_km DECIMAL(9,2) NOT NULL,
        planned_minutes SMALLINT NOT NULL,
        CONSTRAINT PK_Route_Segment PRIMARY KEY (route_id, segment_no),
        CONSTRAINT FK_RouteSegment_Route FOREIGN KEY (route_id) REFERENCES dbo.Route(route_id),
        CONSTRAINT FK_RouteSegment_From FOREIGN KEY (from_terminal_id) REFERENCES dbo.Terminal(terminal_id),
        CONSTRAINT FK_RouteSegment_To FOREIGN KEY (to_terminal_id) REFERENCES dbo.Terminal(terminal_id),
        CONSTRAINT CK_RouteSegment_Sequence CHECK (segment_no > 0),
        CONSTRAINT CK_RouteSegment_Endpoints CHECK (from_terminal_id <> to_terminal_id),
        CONSTRAINT CK_RouteSegment_Distance CHECK (distance_km > 0),
        CONSTRAINT CK_RouteSegment_Duration CHECK (planned_minutes > 0)
    );
END;
GO
IF OBJECT_ID(N'dbo.Trip', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Trip (
        trip_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Trip PRIMARY KEY,
        route_id BIGINT NOT NULL,
        bus_id BIGINT NOT NULL,
        departure_at DATETIME2(3) NOT NULL,
        arrival_at DATETIME2(3) NOT NULL,
        trip_status VARCHAR(10) COLLATE Latin1_General_100_BIN2 NOT NULL CONSTRAINT DF_Trip_Status DEFAULT 'SCHEDULED',
        CONSTRAINT FK_Trip_Route FOREIGN KEY (route_id) REFERENCES dbo.Route(route_id),
        CONSTRAINT FK_Trip_Bus FOREIGN KEY (bus_id) REFERENCES dbo.Bus(bus_id),
        CONSTRAINT UQ_Trip_BusDeparture UNIQUE (bus_id, departure_at),
        CONSTRAINT CK_Trip_Times CHECK (arrival_at > departure_at),
        CONSTRAINT CK_Trip_Status CHECK (trip_status IN ('SCHEDULED','BOARDING','DEPARTED','COMPLETED','CANCELLED'))
    );
END;
GO
IF OBJECT_ID(N'dbo.Trip_Seat', N'U') IS NULL
BEGIN
    -- This inventory is the saleable seat manifest, not a cached booking-state table.
    CREATE TABLE dbo.Trip_Seat (
        trip_id BIGINT NOT NULL,
        seat_no SMALLINT NOT NULL,
        seat_label VARCHAR(8) NOT NULL,
        seat_class VARCHAR(12) COLLATE Latin1_General_100_BIN2 NOT NULL,
        list_fare DECIMAL(12,2) NOT NULL,
        CONSTRAINT PK_Trip_Seat PRIMARY KEY (trip_id, seat_no),
        CONSTRAINT FK_TripSeat_Trip FOREIGN KEY (trip_id) REFERENCES dbo.Trip(trip_id),
        CONSTRAINT UQ_TripSeat_Label UNIQUE (trip_id, seat_label),
        CONSTRAINT CK_TripSeat_Number CHECK (seat_no BETWEEN 1 AND 80),
        CONSTRAINT CK_TripSeat_Label CHECK (LEN(LTRIM(RTRIM(seat_label))) > 0),
        CONSTRAINT CK_TripSeat_Class CHECK (seat_class IN ('STANDARD','EXECUTIVE','SLEEPER')),
        CONSTRAINT CK_TripSeat_Fare CHECK (list_fare >= 0)
    );
END;
GO
IF OBJECT_ID(N'dbo.Booking', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Booking (
        booking_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Booking PRIMARY KEY,
        booking_reference UNIQUEIDENTIFIER NOT NULL CONSTRAINT DF_Booking_Reference DEFAULT NEWID(),
        passenger_id BIGINT NOT NULL,
        trip_id BIGINT NOT NULL,
        seat_no SMALLINT NOT NULL,
        quoted_fare DECIMAL(12,2) NOT NULL,
        booking_status VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL CONSTRAINT DF_Booking_Status DEFAULT 'HELD',
        created_at DATETIME2(3) NOT NULL CONSTRAINT DF_Booking_Created DEFAULT SYSUTCDATETIME(),
        hold_expires_at DATETIME2(3) NOT NULL CONSTRAINT DF_Booking_Expiry DEFAULT DATEADD(MINUTE,15,SYSUTCDATETIME()),
        confirmed_at DATETIME2(3) NULL,
        cancelled_at DATETIME2(3) NULL,
        released_at DATETIME2(3) NULL,
        row_version ROWVERSION,
        CONSTRAINT UQ_Booking_Reference UNIQUE (booking_reference),
        CONSTRAINT FK_Booking_Passenger FOREIGN KEY (passenger_id) REFERENCES dbo.Passenger(passenger_id),
        CONSTRAINT FK_Booking_Seat FOREIGN KEY (trip_id,seat_no) REFERENCES dbo.Trip_Seat(trip_id,seat_no),
        CONSTRAINT CK_Booking_Fare CHECK (quoted_fare >= 0),
        CONSTRAINT CK_Booking_Deadline CHECK (hold_expires_at > created_at),
        CONSTRAINT CK_Booking_Confirmation CHECK (confirmed_at IS NULL OR (confirmed_at >= created_at AND confirmed_at <= hold_expires_at)),
        CONSTRAINT CK_Booking_Cancellation CHECK (cancelled_at IS NULL OR (cancelled_at >= created_at AND (confirmed_at IS NULL OR cancelled_at >= confirmed_at))),
        CONSTRAINT CK_Booking_Lifecycle CHECK (
            (booking_status = 'HELD' AND confirmed_at IS NULL AND cancelled_at IS NULL AND released_at IS NULL) OR
            (booking_status = 'CONFIRMED' AND confirmed_at IS NOT NULL AND cancelled_at IS NULL AND released_at IS NULL) OR
            (booking_status = 'CANCELLED' AND cancelled_at IS NOT NULL AND released_at IS NOT NULL AND released_at = cancelled_at) OR
            (booking_status = 'EXPIRED' AND confirmed_at IS NULL AND cancelled_at IS NULL AND released_at IS NOT NULL AND released_at >= hold_expires_at)
        )
    );
END;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.Booking') AND name = 'UX_Booking_ActiveSeat')
    CREATE UNIQUE INDEX UX_Booking_ActiveSeat ON dbo.Booking(trip_id,seat_no) WHERE released_at IS NULL;
GO
IF OBJECT_ID(N'dbo.Payment', N'U') IS NULL
BEGIN
    -- Each row is one charge/refund attempt against a booking, never a float balance.
    CREATE TABLE dbo.Payment (
        payment_id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_Payment PRIMARY KEY,
        booking_id BIGINT NOT NULL,
        operation_kind VARCHAR(6) COLLATE Latin1_General_100_BIN2 NOT NULL,
        amount DECIMAL(12,2) NOT NULL,
        payment_status VARCHAR(9) COLLATE Latin1_General_100_BIN2 NOT NULL CONSTRAINT DF_Payment_Status DEFAULT 'PENDING',
        gateway_provider VARCHAR(32) COLLATE Latin1_General_100_BIN2 NOT NULL,
        gateway_event_id VARCHAR(128) COLLATE Latin1_General_100_BIN2 NULL,
        failure_code VARCHAR(64) NULL,
        created_at DATETIME2(3) NOT NULL CONSTRAINT DF_Payment_Created DEFAULT SYSUTCDATETIME(),
        settled_at DATETIME2(3) NULL,
        row_version ROWVERSION,
        CONSTRAINT FK_Payment_Booking FOREIGN KEY (booking_id) REFERENCES dbo.Booking(booking_id),
        CONSTRAINT CK_Payment_Kind CHECK (operation_kind IN ('CHARGE','REFUND')),
        CONSTRAINT CK_Payment_Amount CHECK (amount > 0),
        CONSTRAINT CK_Payment_Provider CHECK (LEN(LTRIM(RTRIM(gateway_provider))) > 0),
        CONSTRAINT CK_Payment_Event CHECK ((gateway_event_id IS NULL OR LEN(LTRIM(RTRIM(gateway_event_id))) > 0) AND (payment_status <> 'SUCCEEDED' OR gateway_event_id IS NOT NULL)),
        CONSTRAINT CK_Payment_Lifecycle CHECK (
            (payment_status = 'PENDING' AND settled_at IS NULL) OR
            (payment_status IN ('SUCCEEDED','FAILED','CANCELLED') AND settled_at IS NOT NULL AND settled_at >= created_at)
        )
    );
END;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.Payment') AND name = 'UX_Payment_GatewayEvent')
    CREATE UNIQUE INDEX UX_Payment_GatewayEvent ON dbo.Payment(gateway_provider,gateway_event_id) WHERE gateway_event_id IS NOT NULL;
