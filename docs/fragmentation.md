# Relational fragmentation design

These fragments are a conceptual distributed-database design. Physically, all
nine SQL relations remain in one SQL Server `safarlink` database. No additional
SQL nodes, partitions, fragment tables, views, replication, or linked servers
have been created. MongoDB's three zoned shards are physically implemented.

Let R = {Lahore, Islamabad, Karachi}. Sigma means row selection, pi means
attribute projection, and semijoin means retaining the left relation's rows
that match a parent fragment. SQL PKs/FKs and non-null region CHECK constraints
provide the completeness/disjointness assumptions below.

## Horizontal fragments

For each r in R:

- Passenger_r = sigma(home_region=r)(Passenger).
- Bus_r = sigma(home_region=r)(Bus).
- Terminal_r = sigma(region=r)(Terminal).
- Route_r = sigma(owner_region=r)(Route).

Completeness: each region is mandatory and constrained to exactly one of R, so
the union of each relation's three fragments is the whole relation. Disjointness:
a row's single region cannot equal two different region labels. Reconstruction:
UNION ALL preserves all rows and PKs without requiring duplicate elimination.
An unconstrained nullable region would invalidate this proof; the schema rejects it.

## Derived horizontal fragments

- Trip_r = Trip semijoin Route_r on route_id.
- Trip_Seat_r = Trip_Seat semijoin Trip_r on trip_id.
- Booking_r = Booking semijoin Trip_Seat_r on (trip_id, seat_no).
- Payment_r = Payment semijoin Booking_r on booking_id.
- Route_Segment_r = Route_Segment semijoin Route_r on route_id.

Completeness follows inductively: every child has a mandatory, enforced FK to
exactly one parent, and every parent belongs to one region. Disjointness follows
because a child cannot have two parent owners under these keys. Reconstruction
is the union of the three regional fragments, without adding/deleting columns.
Cancelled/expired bookings and refund operations retain the same owner; deriving
Payment from passenger home region would be incorrect for inter-region travel.

Region-to-site allocation is:

| Logical site | Fragments allocated conceptually |
| --- | --- |
| Lahore | Passenger_Lahore, Route_Lahore, Trip_Lahore, Trip_Seat_Lahore, Booking_Lahore, Payment_Lahore and local fleet/terminals |
| Islamabad | Corresponding Islamabad fragments |
| Karachi | Corresponding Karachi fragments |

Changing a parent owner after descendants exist would move derived fragments.
Such changes require controlled transactional migration and synchronization in
a later phase, rather than independently editing children's region fields.
There are deliberately no duplicated region columns in Trip, Booking or Payment.

## Vertical fragments for three relations

| Relation | Fragment A | Fragment B |
| --- | --- | --- |
| Passenger | passenger_id, full_name, home_region, created_at | passenger_id, email, phone |
| Trip | trip_id, route_id, bus_id, departure_at, arrival_at | trip_id, trip_status |
| Booking | booking_id, booking_reference, passenger_id, quoted_fare | booking_id, trip_id, seat_no, booking_status, created_at, hold_expires_at, confirmed_at, cancelled_at, released_at, row_version |

Completeness: A and B's attribute union equals the original relation's complete
attribute set. Disjointness: non-key attributes do not overlap; repeating the PK
is intentional and necessary for reconstruction. Every original row must appear
once in both projections, including rows with null email/timestamps.

Reconstruction is a lossless one-to-one inner join on the repeated PK. Its
uniqueness prevents spurious combinations, while complete projections prevent
missing rows. Filtering out null contact rows would make the join lossy and is
not part of this design. For example:

```sql
-- Conceptual projection/reconstruction, not installed database views.
SELECT a.passenger_id,a.full_name,a.home_region,a.created_at,b.email,b.phone
FROM (SELECT passenger_id,full_name,home_region,created_at FROM dbo.Passenger) a
JOIN (SELECT passenger_id,email,phone FROM dbo.Passenger) b
  ON a.passenger_id=b.passenger_id;
```

Vertical splits can be applied within each horizontal region. A future physical
implementation could keep contact fragments under tighter permissions and route
operational fragments to regional sites. This phase documents the allocation;
it does not claim that splitting a SELECT physically distributed SQL storage or
implemented a security boundary.
Physical SQL distribution would also need a distributed referential-integrity
and transaction strategy; the current FKs are enforced centrally in one database.

## MongoDB physical fragments

For each canonical collection C, C_r contains documents with region=r. Strict
validators require one valid region and a bounded scalar hexadecimal _id. Zone
ranges `[ {region:r,_id:MinKey}, {region:r,_id:MaxKey} )` cover every such ID in
that region and do not overlap other regions. The three fragments reconstruct C
by union. The `(region,_id)` unique shard key prevents duplicate fragment keys.

C_Lahore is allocated to the config shard (lahore_rs), C_Islamabad to
islamabad_rs, and C_Karachi to karachi_rs. This applies to Booking_Activity,
Payment_Event, and Passenger_Review. Live probes verify actual routed shard
names for all nine combinations. Fragmentation is different from replication:
each fragment's shard has three members containing replicas, not three extra
fragments. Everything still runs on one physical host.
