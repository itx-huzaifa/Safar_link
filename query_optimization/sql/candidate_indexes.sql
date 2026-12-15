-- Experimental DDL reference only. The harness applies candidates individually.
-- Do not treat this file as the retained deployment set.
SET ANSI_NULLS ON; SET QUOTED_IDENTIFIER ON; SET ANSI_PADDING ON;
SET ANSI_WARNINGS ON; SET ARITHABORT ON; SET CONCAT_NULL_YIELDS_NULL ON; SET NUMERIC_ROUNDABORT OFF;

CREATE NONCLUSTERED INDEX [IX_P6_Booking_TripStatus] ON [dbo].[Booking] (trip_id,booking_status) INCLUDE(passenger_id,seat_no,quoted_fare,created_at,booking_reference);
CREATE NONCLUSTERED INDEX [IX_P6_Payment_BookingStatus] ON [dbo].[Payment] (booking_id,payment_status) INCLUDE(operation_kind,amount,settled_at);
CREATE NONCLUSTERED INDEX [IX_P6_Payment_Refund] ON [dbo].[Payment] (booking_id) INCLUDE(amount,settled_at) WHERE operation_kind='REFUND' AND payment_status='SUCCEEDED';
CREATE NONCLUSTERED INDEX [IX_P6_Booking_PassengerRecent] ON [dbo].[Booking] (passenger_id,created_at DESC,booking_id DESC) INCLUDE(booking_reference,trip_id,seat_no,quoted_fare,booking_status,hold_expires_at,confirmed_at,cancelled_at,released_at);
CREATE NONCLUSTERED INDEX [IX_P6_Payment_Settled] ON [dbo].[Payment] (settled_at,payment_id) INCLUDE(booking_id,operation_kind,amount,payment_status);
