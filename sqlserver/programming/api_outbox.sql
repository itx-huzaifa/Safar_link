-- Durable, idempotent SQL-to-Mongo event delivery for the FastAPI layer.
IF OBJECT_ID(N'dbo.ApiEventOutbox', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ApiEventOutbox (
        event_id CHAR(32) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ApiEventOutbox PRIMARY KEY,
        collection_name VARCHAR(32) NOT NULL,
        payload NVARCHAR(MAX) NOT NULL,
        created_at DATETIME2(3) NOT NULL CONSTRAINT DF_ApiEventOutbox_Created DEFAULT SYSUTCDATETIME(),
        attempts INT NOT NULL CONSTRAINT DF_ApiEventOutbox_Attempts DEFAULT 0,
        synced_at DATETIME2(3) NULL,
        last_error VARCHAR(40) NULL,
        CONSTRAINT CK_ApiEventOutbox_Collection CHECK (collection_name IN ('Booking_Activity','Payment_Event')),
        CONSTRAINT CK_ApiEventOutbox_Attempts CHECK (attempts >= 0),
        CONSTRAINT CK_ApiEventOutbox_Payload CHECK (ISJSON(payload)=1)
    );
END;
GO
