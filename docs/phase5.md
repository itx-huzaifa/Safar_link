# Phase 5 — relational database programming

This phase adds five analytics statements and exactly seven SQL objects: two
views, two stored procedures, one scalar function and two triggers. The nine
normalized tables, primary/foreign keys, CHECK constraints, DECIMAL amounts and
eighteen correctness indexes are preserved. No performance indexes, services,
application endpoints or frontend pages are added.

## Install and reproduce

Activate the existing virtual environment and retain the private `.env`.
The group-3 Phase 4 artifacts must remain under `data_generation/output/`.

```bash
# Existing Phase 4 database: install/reapply definitions without changing rows.
python -m scripts.initialize_programming
SAFARLINK_INTEGRATION=1 python -m pytest -q --tb=short -o junit_family=xunit1 --junitxml=evidence/current_programming_tests.xml
python -m scripts.verify_programming --tests-xml evidence/current_programming_tests.xml --output evidence/current_programming.json
python -m scripts.run_relational_queries --as-of 2026-01-01T00:00:00 --output evidence/current_queries.json
python -m scripts.verify_infrastructure --output evidence/current_infrastructure.json
git diff --check
```

The verifier checks live catalogs and both views, executes all five queries,
records the supplied completed JUnit run and independently runs the full Phase 4
dataset verifier. It **does not execute pytest** itself; run the preceding pytest
command first. Its companion `_dataset.json` contains all 63 detailed dataset
checks. JSON, JUnit XML and command transcripts are the textual implementation
evidence; no screenshots or execution plans are invented.

On a **new empty environment**, preserve the phase order: prepare credentials,
start infrastructure, initialize schema, generate/load/verify seed-3 data, **then**
install programming objects. The booking trigger deliberately requires new
bookings to enter as HELD. Historical Phase 4 final-state imports therefore run
before trigger installation. Replaying an already-completed load still verifies
the identical content and inserts nothing. Do not disable business triggers or
delete volumes merely to rerun initialization.

`initialize_programming` uses CREATE OR ALTER in one DDL transaction, with
ANSI_NULLS and QUOTED_IDENTIFIER enabled. It installs views, function, triggers
and procedures in that order, checks the seven-object inventory, then commits.
An installation error rolls back the definition changes. It never updates the
seeded business rows. Query scripts are parameterized bodies: the Python runner
binds `@region` and `@as_of` with its shared validated header. In a SQL editor,
declare those variables in the same batch before pasting a query body, e.g.:

```sql
DECLARE @region varchar(50)=NULL, @as_of datetime2(3)='2026-01-01T00:00:00';
-- Paste one sqlserver/queries/NN_*.sql statement here, without an intervening GO.
```

The runner accepts `--region Lahore`, `Islamabad` or `Karachi`; omitted means all
owners. The default reporting cutoff is the fixed dataset snapshot, 2026-01-01
UTC. A supplied timezone offset is converted to UTC. Invalid region and NULL
cutoff tests are actual rejected executions, not intentionally malformed SQL.

## Five advanced queries

| File | Business question | SQL features and viva explanation |
| --- | --- | --- |
| `01_route_revenue.sql` | Which completed routes earn the most net revenue, with what capacity and occupancy? | Joins Route, Trip, Bus, inventory view, payment summary, first/last Route_Segment and both Terminal roles. Endpoint and payment aggregates each contribute one row at their join grain. Refunds are subtracted once. |
| `02_monthly_cashflow.sql` | What charges, refunds and unsuccessful operations occurred per region/month? | Conditional SUM and CASE classify positive/zero/negative net cash. Settlement date controls the cash period; failed/cancelled attempts count as unsuccessful attempts and contribute no cash. |
| `03_high_value_passengers.sql` | Who spends above the average passenger in their own home region? | A correlated scalar subquery refers to the outer passenger's home region. A CTE includes zero-spend passengers in each region's average. TOP 20 and a deterministic ID tie-break give a concise ranking; CASE labels frequent travellers. |
| `04_above_average_routes.sql` | Which routes exceed the selected cohort's mean net revenue? | The scalar AVG subquery has no outer-row reference, so it is non-correlated. Routes with zero qualifying bookings remain in the denominator. This differs from comparing every route with a separate regional average. |
| `05_regional_conversion.sql` | How do reservation conversion, occupancy, refunds and outstanding balances compare across owners? | Separate booking/money and inventory CTEs are joined only after regional aggregation. CASE flags outstanding refundable balances. Booking conversion and seat occupancy have different denominators. |

Queries 1, 3, 4 and 5 select a trip cohort by arrival cutoff (query 1 explicitly
requires COMPLETED trips; query 3 requires completed journeys). Their money
columns describe the **current lifetime balances of that cohort**. They are not
historical time-travel reconstructions of status or payment balances at the
cutoff. Query 2 is a settlement-time cash report. This distinction avoids
pretending the schema contains temporal status history that it does not store.

Never join raw Payment rows directly to raw Trip_Seat rows and then sum money:
multiple payment attempts and forty seats would multiply totals. Pre-aggregation
in the views/CTEs prevents this common advanced-join mistake. All reported money
is PKR and uses DECIMAL; Python saves decimal results as strings to preserve cents.
The captured query durations are individual executions, not optimized benchmark
claims. Formal plan analysis and index tuning remain Phase 6 work.

## Views

`vw_TripAvailability` returns one row per Trip, including a zero-seat trip. Its
left joins count inventory, confirmed seats, unexpired holds and expired but
unreleased holds. Any unreleased hold still occupies a seat under the existing
unique index. Available inventory excludes those claims; reclaim happens only
when the hold procedure explicitly expires an unpaid stale hold. The view does
not silently release anything.

`confirmed_occupancy_percent` is confirmed seats / capacity. `allocation_percent`
also includes unreleased holds. NULLIF protects a zero-capacity trip from division
by zero. `saleable_seats` is zero when departure has passed, the trip is not
SCHEDULED/BOARDING, the route is not ACTIVE, or the bus is not ACTIVE. Thus the
historical completed dataset can have unallocated inventory while having no
seats for sale today. Time-dependent fields describe query time, not a stored
availability cache.

`vw_BookingPaymentSummary` returns one row per Booking. It aggregates attempts
before joining bookings, then exposes successful charges, successful refunds,
net paid, pending/unsuccessful attempt counts, route owner and lifecycle fields.
CASE distinguishes PAID, PARTIAL, PENDING, UNPAID, REFUNDED and REFUND_DUE. Its
`refundable_balance` follows the function's pre-departure cancellation rule.
Reporting columns do not become new stored balance attributes or denormalize the
base tables. The derived aggregate fields cannot be directly updated; actual
unsuccessful view-write tests capture SQL Server's rejection.

## Procedures and transaction ownership

### `usp_HoldSeat`

Inputs: `@passenger_id`, `@trip_id`, `@seat_no`, optional `@hold_minutes` (1–15,
default 15). Returns booking ID/reference, HELD status, agreed fare and hold times.

1. Begin a transaction, or create a savepoint inside the caller's transaction.
2. Validate the passenger and lock the exact Trip_Seat key with UPDLOCK/HOLDLOCK.
   Read and retain locks on trip, route and bus eligibility.
3. Lock the active allocation key through the existing filtered unique index.
   If an unpaid HELD claim has expired, move it to EXPIRED and release it before
   creating the new claim. A funded hold is rejected for explicit reconciliation.
4. Reject an occupied seat; otherwise copy the inventory fare into the booking's
   immutable quote, insert a HELD booking and return its identity.

The unique active-seat index remains the final backstop even for direct SQL
writers that ignore the procedure's lock order. A second simultaneous procedure
request sees the committed winning claim and is rejected. Hold creation itself
is not request-idempotent: retrying an already-created hold reports occupied;
the returned booking ID is the subsequent confirmation key.

### `usp_ConfirmBooking`

Inputs: booking ID, gateway provider, gateway event ID, amount and optional
`@simulate_success` (default 1). Returns booking ID, payment ID, current/original
confirmation result and `already_processed`.

1. Lock the Booking parent with UPDLOCK/HOLDLOCK. Acquire a transaction-owned
   application lock on the provider/event key, which serializes identical keys
   even when different bookings compete for them.
2. Look for the existing authoritative event. If its booking, charge kind,
   amount and SUCCEEDED status match, return its original payment ID without a
   new write. A mismatched event payload is rejected. A retry after cancellation
   returns the recorded payment and current CANCELLED state; it never revives it.
3. For a new event require a current, unexpired HELD booking, matching positive
   agreed fare, a future accepting trip, active bus and active route.
4. Insert one PENDING simulated charge; if simulation declines, THROW and roll
   back the operation. On success update it to SUCCEEDED, then confirm the booking
   with the same UTC timestamp. Commit only when the procedure owns the transaction.

The gateway unique index prevents duplicate authoritative operations even if
another writer bypasses the application lock. The procedure rejects an already
confirmed booking when a different gateway key is supplied. Zero fares remain
legal in the base schema but these two **paid-booking** procedures reject them:
Payment.amount must be positive, so a fabricated zero-value successful payment
would violate the existing constraint. Complimentary travel needs a separate
future workflow rather than weakened constraints.

Both procedures use TRY/CATCH, XACT_ABORT and THROW. With no ambient transaction
they own BEGIN/COMMIT/ROLLBACK. With an existing transaction, success leaves its
commit to the caller; errors roll back to a savepoint only if XACT_STATE permits
it. A THROW can doom the caller transaction, or SQL Server can roll it back at
the client batch boundary. The caller must call rollback after errors and retry
the entire unit of work. Tests cover successful outer rollback and failed nested
calls. Do not infer committed success merely because a nested call returned a row.

No network payment gateway is called. Atomicity here covers SQL simulation and
SQL booking state only; it does not claim an atomic external financial transfer
or cross-database Mongo transaction. A declined simulation leaves no pending
attempt row and does not confirm the booking.

## Refund function

`fn_RefundableAmount(@booking_id)` returns DECIMAL(12,2), or NULL when the booking
does not exist. The rule is: a CANCELLED booking whose `cancelled_at` is strictly
before Trip.departure_at is eligible for **100% of successful charges minus
successful refunds already settled**, never below zero. Other statuses and
cancellations at/after departure return zero. Pending/failed/cancelled attempts
contribute no money. A refund may settle after departure if the cancellation was
eligible earlier. There are no fees, percentage tiers or implicit current-time
changes. This uses recorded cancellation time rather than a caller-supplied date
that could manipulate eligibility. It calculates a quote; it does not reserve
money or write a refund. The payment trigger rechecks authoritative totals when
a refund actually succeeds.

## Triggers

```mermaid
stateDiagram-v2
    [*] --> HELD
    HELD --> CONFIRMED: full successful charge
    HELD --> CANCELLED
    HELD --> EXPIRED: unpaid, deadline reached in hold procedure
    CONFIRMED --> CANCELLED
    CANCELLED --> [*]
    EXPIRED --> [*]
```

`tr_Booking_StatusGuard` examines the entire inserted/deleted sets. New rows must
start HELD. Updates allow the arrows above or unchanged state; a terminal booking
cannot be revived. Passenger/seat/reference, quote, creation time and deadline
are immutable. Lifecycle timestamp changes must accompany a valid transition;
prior confirmation is preserved on cancellation. A HELD→CONFIRMED transition
needs full net successful payment and no charge settled after the confirmation
timestamp. A positive funded hold cannot expire. Existing CHECK constraints still
enforce each row's timestamp/status shape. This guard is deliberately not a
complete scheduling or wall-clock workflow for arbitrary administrative imports;
the procedures perform current-time and operational eligibility checks.

`tr_Payment_FinancialGuard` runs after INSERT/UPDATE/DELETE. It locks every affected
Booking parent and recomputes successful charge/refund totals from current data.
Successful charges cannot exceed the immutable fare; successful refunds cannot
exceed successful charges; confirmed allocations must retain their full paid
balance. A newly successful charge needs HELD/CONFIRMED status. A newly successful
refund needs an eligible pre-departure cancellation and a creation timestamp at
or after cancellation. Existing successful charge history remains valid after
the booking is cancelled; harmless updates do not reinterpret it as a new charge.

Payment identity, operation kind, amount, provider and creation timestamp cannot
be rewritten. A non-null gateway event binding cannot change. PENDING attempts
may progress to a terminal state, but terminal status/settlement/failure fields
cannot be rewritten. SQL's existing unique provider/event index remains the
idempotency authority. Failed and pending attempts are not added to money totals.

The trigger validates **post-statement totals per booking**, including all rows
in a multi-row statement. Two refunds of 300 against one 500 charge are rejected
together even though each individual refund is below 500. A batch affecting
multiple bookings fails in full if any affected booking violates a rule. DELETE
also checks the resulting totals, preventing removal of backing charges while
refunds remain. This is not an append-only ledger permission system: the current
lab administrator can delete a whole isolated cancelled fixture's payment set.
Production account/retention restrictions remain outside this phase. No special
session bypass, trigger disabling or test-only database exception is introduced.

## Concurrency scope and actual rejection cases

Procedure writers take their Booking lock before Payment changes. Trigger-level
parent locks also serialize aggregate checks for direct writers, but AFTER
triggers run after the payment rows are first locked. Uncoordinated direct DML
can therefore encounter a deadlock; SQL Server rolls back a victim rather than
allowing the financial cap to be exceeded. The basic two-refund check observed
this possibility: one 300 refund succeeded, the victim rolled back, and retrying
its unchanged event then received error 51052 because only 200 remained.

This is a documented correctness and retry boundary, not a claim of zero
deadlocks. Use the prescribed procedure paths for hold/confirmation and preserve
gateway identifiers on retries. Formal lock-order, deadlock and recovery
experiments remain Phase 7; broad performance-index tuning remains Phase 6.

| Component | Successful evidence | Unsuccessful evidence |
| --- | --- | --- |
| Five queries | Actual nonempty dataset/region results | Each rejects unknown region and NULL cutoff; each returns an empty result for a pre-dataset cutoff |
| Availability view | HELD claim, expired blocked hold and zero-capacity cases | Derived capacity cannot be updated |
| Payment summary view | PAID and partial REFUND_DUE balances | Derived successful-charge total cannot be updated |
| Hold procedure | New hold and stale-unpaid-hold reclaim | Missing passenger/seat, duration, occupied seat, closed trip/route/bus, zero fare and funded stale hold |
| Confirmation procedure | Atomic success, identical retry, cancelled-booking retry and caller-owned rollback | Expiry, wrong amount, malformed IDs, conflicting event, new event after confirmation, closed trip and declined simulation leave no new charge |
| Refund function | Full and partial remaining refunds | Missing booking→NULL; unpaid/active/late cancellation→0; exact departure boundary→0 |
| Booking trigger | Valid multi-row cancellation/confirmation | Revival, changed contract, final-state INSERT and partially funded multi-row confirmation are rejected atomically |
| Payment trigger | Split charges/refunds within totals and immutable historical no-op | Multi-row overcharge/overrefund, pending settlement over cap, invalid refund eligibility, rewritten terminal payment and backing-charge deletion |

Basic contention cases check one seat winner and one authoritative payment under
two identical confirmations. They are smoke tests for the procedures' safety,
not the full Phase 7 experiment suite. Tests create unique synthetic passengers,
bus, route and trip IDs. Cleanup cancels confirmed fixture bookings before
deleting only their payment/booking rows, then removes their own parent assets;
all triggers stay enabled. The full seed-data verification runs after cleanup.

Two necessary compatibility changes retain the original schema tests' intent:
triggered Booking/Payment inserts now use OUTPUT INTO for captured identities;
the existing manual confirmation is funded before confirming, and its refund
case cancels before refunding. Its fixture departure is two days after booking
creation, so the cancellation is eligible. No existing assertion is removed or
constraint relaxed.

The initial new-test run exposed a Python `as_dict=True` helper error for unnamed
scalar SELECT columns. A tuple-based scalar helper corrected it. A subsequent
assertion was corrected to accept the observed batch-boundary rollback state
alongside uncommittable state. Historical failed JUnit files are retained, with
the final complete suite reported separately.

## Captured final results

The final live suite passed **148 tests in 32.73 seconds**: all original 96 and
52 new programming cases, with no failures/errors/skips. The offline/default
command passed nineteen tests and skipped the 129 opt-in live cases. The initial
failed test artifacts remain separate from `phase5_tests_final.xml`.

`phase5_verification.json` contains the seven installed module hashes, enabled
triggers, unchanged eighteen-index inventory, live view totals, every final query
row and the JUnit success/rejection observations. Its companion
`phase5_verification_dataset.json` passed **63 checks** against all **821,184**
original records, including full SQL hashes, Mongo document comparisons, foreign
keys, financial consistency and cross-database row-version references. All
temporary fixtures were removed. Nine base tables, nine FKs and 37 CHECK
constraints remain unchanged.

| Query | Actual result rows | Final captured execution seconds |
| --- | ---: | ---: |
| Route revenue and itinerary | 15 | 4.664 |
| Regional monthly cash flow | 45 | 0.366 |
| Passengers above own-region average | 20 (TOP 20) | 0.414 |
| Routes above cohort mean | 10 | 0.283 |
| Regional conversion and occupancy | 3 | 4.127 |

These are actual final executions after fixture cleanup, not optimized or
repeated-load performance estimates. The initial standalone run has different
measured durations and is retained separately. The final result rows are also
extracted into `phase5_queries_final.json`, with their source identified.

The 5,000 trips have **200,000 seats**, **90,000 confirmed allocations**, **110,000
unallocated inventory seats** and **45.00%** confirmed occupancy. All are past
completed trips, so currently saleable seats are zero. The 120,000 booking
summaries total **PKR 525,087,900.00 charges**, **30,129,300.00 refunds** and
**494,958,600.00 net paid**. The remaining refundable balance is zero.

| Logical owner | Bookings | Net paid (PKR) | Confirmation / occupancy |
| --- | ---: | ---: | --- |
| Lahore | 40,008 | 117,639,000.00 | 75.00% / 45.00% |
| Islamabad | 40,008 | 166,813,200.00 | 75.00% / 45.00% |
| Karachi | 39,984 | 210,506,400.00 | 75.00% / 45.00% |

The highest-spending returned passenger is synthetic passenger **71**, with 72
completed confirmed bookings and PKR **405,500.00** spending, above their Karachi
home-region average of PKR **10,103.00**. Route `SYN-R02` is the first route in
the revenue ordering, with 334 completed trips, 6,012 confirmed seats and PKR
**46,893,600.00** net revenue. Query 4's whole-cohort route average is PKR
**32,997,240.00**. These examples come from the captured rows, not invented cases.

Seven independent arithmetic reconciliations in the summary compare route,
cash-flow and regional sums to the view totals and check the passenger/route
threshold comparisons; all passed. The eleven containers retained their IDs,
had zero restarts/OOM kills and remained healthy. The seven unrelated containers
remained running, and all original 55 volumes plus the project's ten remained.
The infrastructure snapshot reported 4.794 GiB container memory (not a peak).

The remaining operational limitation is direct-writer deadlock/retry behavior
described above. Real gateway integration, event publishing and complimentary
travel are outside this phase. No credentials, volumes or seed data were reset;
no commit or push was made. `phase5_commands.txt` and `phase5_changes.txt` list the
execution workflow and exact Phase 5 file scope.

## Viva checkpoints

1. Trace one hold through seat locking, stale claim release, quote copying and
   the filtered unique index. Explain why a timestamp alone does not free a seat.
2. Retry one confirmation with the same gateway key, then with a changed amount
   or booking ID. Show the same payment ID versus an actual rejection.
3. Explain the difference between procedure-owned and caller-owned transactions,
   including the rollback obligation after THROW/XACT_ABORT.
4. Insert two 300 refunds in one statement against a 500 charge; explain why
   checking each row separately would be wrong, and why the whole batch rolls back.
5. Contrast a settlement-month cash report with lifetime route-cohort balances.
   Explain how pre-aggregation prevents money and seat counts from multiplying.
6. Point to the outer `c.home_region` reference in query 3 and its absence from
   query 4's AVG subquery; identify CASE classification in queries 2, 3 and 5.
7. Explain that normalized tables remain unchanged; the views derive balances
   and occupancy, and the function reads eligible balances without storing them.

References: [SQL Server OUTPUT restrictions](https://learn.microsoft.com/en-us/sql/t-sql/queries/output-clause-transact-sql/),
[inserted/deleted tables](https://learn.microsoft.com/en-us/sql/relational-databases/triggers/use-the-inserted-and-deleted-tables),
[transaction-owned application locks](https://learn.microsoft.com/sql/relational-databases/system-stored-procedures/sp-getapplock-transact-sql),
[THROW and XACT_ABORT](https://learn.microsoft.com/en-us/sql/t-sql/statements/set-xact-abort-transact-sql).
