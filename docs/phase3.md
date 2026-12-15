# Phase 3: database design and schema implementation

## Scope and naming

SQL Server's `safarlink` application database contains exactly the nine requested
entities. The existing infrastructure connection defaults to `master`;
`SQLSERVER_APP_DATABASE` selects the application database and defaults to
`safarlink`. The private .env and existing volumes are preserved. MongoDB uses
`safarlink.Booking_Activity`, `safarlink.Payment_Event`, and
`safarlink.Passenger_Review`, with the exact requested casing.

One Booking represents one passenger's allocation of one seat for an entire
Trip. Route_Segment describes an ordered itinerary, not partial-leg seat resale.
Group orders and partial-leg reuse are outside this schema. All SQL timestamps
are UTC DATETIME2(3). All monetary values are PKR DECIMAL(12,2), not float/money.
Regions are allocation-policy labels, not coordinates or separate SQL servers.

## Entities, keys, and relationships

| Entity | Primary / alternate keys | Meaning and references |
| --- | --- | --- |
| Passenger | passenger_id; conditional unique non-null email | Contact information and logical home region; phones may be shared |
| Bus | bus_id; registration_no | Vehicle identity, class, home region, operational status |
| Terminal | terminal_id; terminal_code | Named terminal, address, allocation region |
| Route | route_id; route_code | Route definition and explicit owner_region policy |
| Route_Segment | (route_id, segment_no) | Ordered leg; FKs to Route and two Terminal roles |
| Trip | trip_id; (bus_id, departure_at) | Scheduled instance; FKs to Route and Bus |
| Trip_Seat | (trip_id, seat_no); (trip_id, seat_label) | Saleable inventory and advertised fare for a Trip |
| Booking | booking_id; booking_reference | Passenger and exact Trip_Seat; price agreement and allocation lifecycle |
| Payment | payment_id; conditional (gateway_provider, gateway_event_id) | One charge/refund attempt against a Booking |

Every child references exactly one parent per FK role. Each parent can have
zero to many children. Draft Routes can have zero segments; an operational route
must later be validated to contain a connected, ordered itinerary. A seat can
have many historical cancelled/expired bookings, but at most one unreleased
booking. A Booking can have zero to many Payment attempts/refund operations.
No cascading deletes remove booking or financial history.

```mermaid
erDiagram
    Passenger ||--o{ Booking : makes
    Bus ||--o{ Trip : operates
    Route ||--o{ Trip : schedules
    Route ||--o{ Route_Segment : contains
    Terminal ||--o{ Route_Segment : departs_from
    Terminal ||--o{ Route_Segment : arrives_at
    Trip ||--o{ Trip_Seat : inventories
    Trip_Seat ||--o{ Booking : allocation_history
    Booking ||--o{ Payment : financial_operations
    Passenger {
        bigint passenger_id PK
        string full_name
        string email
        string home_region
    }
    Bus {
        bigint bus_id PK
        string registration_no UK
        string service_class
        string operational_status
    }
    Terminal {
        bigint terminal_id PK
        string terminal_code UK
        string region
    }
    Route {
        bigint route_id PK
        string route_code UK
        string owner_region
    }
    Route_Segment {
        bigint route_id PK,FK
        smallint segment_no PK
        bigint from_terminal_id FK
        bigint to_terminal_id FK
    }
    Trip {
        bigint trip_id PK
        bigint route_id FK
        bigint bus_id FK
        datetime departure_at
        datetime arrival_at
    }
    Trip_Seat {
        bigint trip_id PK,FK
        smallint seat_no PK
        string seat_label
        decimal list_fare
    }
    Booking {
        bigint booking_id PK
        uuid booking_reference UK
        bigint passenger_id FK
        bigint trip_id FK
        smallint seat_no FK
        decimal quoted_fare
        string booking_status
        datetime hold_expires_at
        datetime released_at
    }
    Payment {
        bigint payment_id PK
        bigint booking_id FK
        string operation_kind
        decimal amount
        string payment_status
        string gateway_event_id
    }
```

## Functional dependencies and normalization

For each row below, either listed candidate key determines every other stored
attribute in that entity. The declared business FDs have only superkey
determinants, so the base relations satisfy BCNF and therefore 3NF.

| Relation | Nontrivial FD determinants |
| --- | --- |
| Passenger | passenger_id -> name, email, phone, home_region, created_at |
| Bus | bus_id or registration_no -> vehicle_label, service_class, home_region, operational_status |
| Terminal | terminal_id or terminal_code -> terminal_name, region, address |
| Route | route_id or route_code -> route_name, owner_region, route_status |
| Route_Segment | (route_id, segment_no) -> from_terminal_id, to_terminal_id, distance_km, planned_minutes |
| Trip | trip_id or (bus_id, departure_at) -> route_id, bus_id, departure_at, arrival_at, trip_status |
| Trip_Seat | (trip_id, seat_no) or (trip_id, seat_label) -> remaining seat attributes |
| Booking | booking_id or booking_reference -> passenger, seat key, quote, status, lifecycle timestamps, row_version |
| Payment | payment_id -> booking_id, operation_kind, amount, status, provider/event, failure_code, timestamps, row_version |

Non-null email and non-null provider/event pairs have conditional uniqueness;
they are not falsely treated as unconditional candidate keys over nullable rows.
The same phone can belong to multiple passengers. Registration/code keys have
normal SQL Server case-insensitive uniqueness; region/status codes and gateway
identifiers use binary collation for exact-case contracts.

There are no stored route totals, booking balances, duplicated endpoint names,
or copied seat-availability flags. Route origin/destination are derived from
first/last segments; distance is the segment sum. owner_region is an independent
allocation policy, not a redundant copy of a terminal, bus, or passenger region.
Seat labels may vary by trip layout; they do not globally determine seat_no.
Individual seats in the same class may have different advertised fares, so no
(trip_id, seat_class) -> list_fare dependency is assumed. Different routes may
take different roads between the same terminal pair; that pair does not globally
determine a segment's distance or travel time.

Trip_Seat is the explicit saleable manifest. Capacity is COUNT(*) for that Trip,
not a second Bus.capacity value that can disagree. Seat numbers are restricted
to 1..80, and labels are unique within a Trip. The schema does not model a
manufacturer's physical seat-layout catalog; provisioning the correct manifest
for a vehicle is a later administrative/transactional responsibility.

Booking.quoted_fare is the agreed price at purchase/hold time, which may differ
from the current advertised list_fare. It is an independent historical contract,
not a cache that must track later fare changes. SQL base tables otherwise have
no intentional denormalization. MongoDB event snapshots intentionally duplicate
SQL facts for observability and are governed by the ownership rules below.

## Correctness guarantees and lifecycle

`sqlserver/schema.sql` creates nine PKs, nine FKs, six alternate-key constraints,
37 CHECK constraints, defaults, and only correctness-required indexes. The three
filtered unique indexes protect optional email uniqueness, active seat claims,
and non-null gateway event IDs. There are no performance-only indexes.

| State domain | Values |
| --- | --- |
| Bus | ACTIVE, MAINTENANCE, RETIRED |
| Route | DRAFT, ACTIVE, RETIRED |
| Trip | SCHEDULED, BOARDING, DEPARTED, COMPLETED, CANCELLED |
| Booking | HELD, CONFIRMED, CANCELLED, EXPIRED |
| Derived seat availability | AVAILABLE, HELD, BOOKED |
| Payment operation_kind | CHARGE, REFUND |
| Payment status | PENDING, SUCCEEDED, FAILED, CANCELLED |

A composite FK from Booking(trip_id, seat_no) to Trip_Seat rejects absent seats
and mismatched trip/seat pairs. `UX_Booking_ActiveSeat` is UNIQUE on that pair
WHERE released_at IS NULL. CHECK constraints require exactly HELD/CONFIRMED rows
to remain unreleased. SQL Server's unique-index locking, not a Python mutex,
prevents two concurrent connections from acquiring the same active seat.

Holds default to fifteen minutes. HELD has no confirmation/cancellation/release
timestamps. CONFIRMED requires confirmation within the stored hold window.
CANCELLED requires equal non-null cancelled_at/released_at and retains any prior
confirmation. EXPIRED requires release at or after the deadline. Passing time
alone does not modify a row or the filtered index: a late expiry worker leaves
a seat conservatively occupied until it explicitly releases the hold.

Seat availability has one source of truth and is queried without creating a view:

```sql
SELECT s.trip_id, s.seat_no,
       CASE b.booking_status WHEN 'HELD' THEN 'HELD'
            WHEN 'CONFIRMED' THEN 'BOOKED' ELSE 'AVAILABLE' END AS seat_status
FROM dbo.Trip_Seat AS s
LEFT JOIN dbo.Booking AS b
  ON b.trip_id=s.trip_id AND b.seat_no=s.seat_no AND b.released_at IS NULL;
```

Each Payment row is one financial operation. Refund amounts are positive with
operation_kind=REFUND; they are not negative charges or duplicated mutable refund
balances. Net settled funds are SUM(successful charges) - SUM(successful refunds)
per Booking. The scoped unique gateway key prevents a replayed event from being
recorded as another charge or refund. Null event IDs permit multiple pending
attempts; success requires an event ID. Gateway IDs are case-sensitive.
The provider is a trusted integration namespace, not arbitrary client input.
Once a gateway outcome ID is bound to an operation it must not be replaced;
future controlled write code must enforce that immutability. Progress webhook
events do not become additional successful financial operations. The unique
index protects current keys, not a history of keys removed by an administrator.

Booking/Payment ROWVERSION columns are engine-managed eight-byte concurrency
versions, not timestamps or gap-free sequences. Mongo source_version is their
16-character hexadecimal representation. It orders changes to the same source
row, not commits across unrelated entities, and is not a lossless CDC cursor.

Pure CHECK/FK constraints validate row shape, not legal transitions from a prior
state or arbitrary cross-row aggregates. The later relational-programming and
transaction phases must enforce route continuity, bus eligibility/overlapping
schedules, trip departure gates, confirmation/payment policy, cumulative charge
and refund limits, review eligibility, and immutable ownership after use. In
particular, all financial writers must serialize on the Booking while checking
settled totals and posting a refund. These rules are documented, not falsely
claimed as enforced by a deferred trigger or complete business API.

## MongoDB document models and physical distribution

`mongodb/validators.json` uses strict/error JSON Schema validation. Top-level
unknown fields are rejected; typed nested structures allow controlled extensibility.
Examples in `mongodb_examples.json` use Extended JSON to show actual BSON dates,
64-bit identifiers, and Decimal128. Those examples are illustrative, not inserted
dataset records or claimed execution evidence.

| Collection | Model |
| --- | --- |
| Booking_Activity | Stable event ID, region, booking ID, activity enum, UTC occurred_at, SQL source/version, typed actor, extensible details/context |
| Payment_Event | SQL booking/payment IDs, source/version, operation/status, positive Decimal128 amount, PKR, gateway provider/event and redacted metadata |
| Passenger_Review | SQL passenger/booking/trip references, integer rating 1..5, text/title, tags, aspect ratings, moderation and revision |

All three use the ranged shard key `{region: 1, _id: 1}` and its unique compound
index. The validator requires region to be Lahore, Islamabad, or Karachi and
_id to be a 32-character lowercase hexadecimal string. Therefore every valid
key belongs to exactly one of the configured regional ranges, whose second
component is bounded by MinKey/MaxKey. Region plus ID is the enforced unique
key. An ID alone is not guaranteed globally unique across regions: producers
must retain stable IDs and the canonical SQL-derived region. Payment idempotency
is enforced authoritatively by SQL's provider/event key, independently of MongoDB.
No per-booking review uniqueness is claimed; review IDs identify review documents.

| Region | Physical MongoDB shard | SQL allocation |
| --- | --- | --- |
| Lahore | config (lahore_rs) | Conceptual owner, central SQL instance |
| Islamabad | islamabad_rs | Conceptual owner, central SQL instance |
| Karachi | karachi_rs | Conceptual owner, central SQL instance |

Unlike Phase 2's metadata-only reservations, the three canonical collections are
now physically sharded. Live tests insert a valid temporary document for every
collection/region pair, read it, and inspect the actual queryPlanner shardName.
There are no benchmark claims from these routing checks. The unused lowercase
Phase 2 reservations are preserved without creating legacy collections or deleting
metadata/data. Source naming now consistently uses the requested canonical case.

## Ownership and synchronization contract

| Data | Authority | MongoDB responsibility |
| --- | --- | --- |
| Passengers, vehicles, terminals, routes, trips | SQL Server | References/minimal contextual snapshots only |
| Seat inventory and booking/hold state | SQL Server | Activity history; never authorizes allocations |
| Charges, refunds, balances, gateway idempotency | SQL Server | Payment event projections; never changes financial truth |
| Review text, ratings and moderation | MongoDB | Authoritative review document; SQL supplies eligibility/references |

For booking/payment/review placement, the canonical owner is
Booking -> Trip_Seat -> Trip -> Route.owner_region. A passenger's home region or
a bus's home region does not change a booking's shard. A refund inherits its
Booking's owner. Review authorship and completed-trip eligibility require a
later SQL check; Mongo validation cannot enforce cross-database foreign keys.

The future synchronization protocol must atomically commit SQL changes and a
SQL outbox intent, publish only after commit through mongos, and retry with the
same (region, event ID). Consumers deduplicate that key and handle source versions
per aggregate. Acknowledgement/reconciliation repairs failed publication. A
restore or ownership migration needs an explicit reconciliation plan; ordinary
producers must not mutate the shard-region key. Sensitive payment instruments,
passwords, and unnecessary contact details must not be copied into metadata.

No outbox, CDC process, publisher, automatic synchronization, or cross-engine
ACID transaction is implemented in Phase 3. A direct SQL-then-Mongo dual write
has a crash window and must not be advertised as reliable synchronization.

## Initialization, verification and viva

```bash
python -m scripts.initialize_schema
python -m scripts.verify_schema --output evidence/phase3_verification.json
# Equivalent explicit test command:
SAFARLINK_INTEGRATION=1 python -m pytest -q tests
# Offline unit tests remain available; live tests skip unless opted in:
python -m pytest -q tests
python -m scripts.verify_infrastructure --output evidence/phase3_infrastructure.json
git diff --check
```

The SQL initializer creates the database only if absent, then creates missing
objects inside a transaction. It never drops/truncates/reseeds existing objects
or rewrites rows. It is a bootstrap script, not an automatic migration engine;
existing incompatible tables require reviewed migrations and verification.
Mongo initialization preserves documents, rejects validator/shard-key drift,
creates the correctness index, reserves zones, and shards only unsharded targets.
Repeated initialization is tested with existing temporary SQL and Mongo records.

Live tests cover all FK roles, unique/check/default behavior, money types,
booking lifecycle, explicit expiry, cancellation/rebooking, two-connection seat
contention, charge/refund rows and event replay, Mongo validation, all nine
regional routing combinations, and non-destructive initialization. Test probes
are rolled back or deleted by their generated keys. The concurrency fixture is
briefly committed so both SQL connections can see it, then explicitly cleaned.
Identity/rowversion counters can advance; they are deliberately not reset.
Schema verification compares row/document counts before and after and records
JUnit case names/results plus actual catalog/validator/shard metadata.

For individual viva preparation, explain why availability is derived, why time
does not automatically expire a hold, why the filtered unique index is the
concurrency guard, why refunds are separate operations, and why MongoDB cannot
be the authority for seat or financial decisions. Demonstrate the composite FK,
identify a candidate key and its FDs, reconstruct a vertical fragment, and trace
a regional probe through mongos. Use the real evidence, not this design narrative,
when stating what was executed. See `fragmentation.md` for reconstruction proofs.

## Observed Phase 3 verification

The live run captured at `2026-12-14T18:59:24.003794+00:00` passed: **81 passed in 6.21s**.
The default offline invocation separately reported 4 passed and 77 skipped in
0.27 seconds. Actual catalogs contain nine tables, nine trusted FKs, 37 trusted
CHECK constraints, 18 correctness indexes, and ten defaults. No user views,
stored procedures, functions, or triggers were created.

The two independent SQL claim connections produced exactly one winner; all nine
collection/region probe combinations routed to their expected shards. Validation
rejected malformed documents and non-Decimal128 payment amounts. Repeat
initialization preserved existing temporary records. All nine SQL row counts
and all three Mongo document counts returned to zero after fixture cleanup.
Identity and rowversion counter advancement is expected and was not reset.

The post-schema infrastructure check passed for all eleven healthy services.
All seven previously running unrelated containers remained running, and all
pre-infrastructure volumes remained present. Docker-reported project memory was
2.735 GiB in that snapshot, not a peak
or dataset/load benchmark. SQL remained authoritative; no automatic cross-store
synchronization or business API was introduced.

See `evidence/phase3_verification.json` for real catalog and validator metadata,
`evidence/phase3_tests.xml` for per-case JUnit results, and
`evidence/phase3_commands.txt` for actual commands/results. The initial 75-test
run is retained separately. `evidence/phase3_changes.txt` lists created and
modified files. Deferred business rules above remain later-phase work, not
claims of current cross-row or cross-engine enforcement.

References: [SQL constraints](https://learn.microsoft.com/en-us/sql/relational-databases/tables/unique-constraints-and-check-constraints),
[MongoDB validation](https://www.mongodb.com/docs/v8.0/core/schema-validation/specify-json-schema/),
[unique sharded keys](https://www.mongodb.com/docs/v8.0/tutorial/maintain-uniqueness-in-sharded-clusters/),
and [zone allocation](https://www.mongodb.com/docs/v8.0/core/zone-sharding/).
