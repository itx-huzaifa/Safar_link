# Phase 6 — relational algebra and observed optimizer behavior

The four trees below are **conceptual logical trees**, not fabricated SQL Server
plans. `σ` selects rows, `π` retains attributes, `γ` groups/aggregates, `⋈` joins,
`⟕` is a left outer join and `⋉` is a semijoin. Sort/order is shown explicitly
because output fingerprints and Top-N require deterministic ordering. SQL Server
can choose a different join order or transform an unrewritten statement already.
Actual physical choices are cited separately by saved plan/node ID.

## Q1: regional booking, passenger and financial detail

Initial logical formulation: join dimensions and raw payments, filter the
completed-trip week/owner/status, then aggregate the wide booking-level row.

```mermaid
flowchart TD
    Q1I0["τ booking_id / π result fields"] --> Q1I1["γ booking attributes; SUM signed successful payments"]
    Q1I1 --> Q1I2["σ owner=Islamabad AND confirmed AND completed AND departure date in week"]
    Q1I2 --> Q1I3["⟕ Payment on booking_id"]
    Q1I3 --> Q1I4["⋈ Route on route_id"]
    Q1I3 --> Q1IP["Payment"]
    Q1I4 --> Q1I5["⋈ Trip on trip_id"]
    Q1I4 --> Q1IR["Route"]
    Q1I5 --> Q1I6["⋈ Passenger on passenger_id"]
    Q1I5 --> Q1IT["Trip"]
    Q1I6 --> Q1IB["Booking"]
    Q1I6 --> Q1IC["Passenger"]
```

Heuristically optimized logical formulation: push each legal filter to its input,
retain just needed columns/join keys, and aggregate eligible payment amounts by
booking before joining the wide passenger/result attributes.

```mermaid
flowchart TD
    Q1O0["τ booking_id / π result; COALESCE missing amount to zero"] --> Q1O1["⟕ grouped payment on booking_id"]
    Q1O1 --> Q1O2["⋈ Passenger on passenger_id"]
    Q1O1 --> Q1O7["γ booking_id; SUM signed amount"]
    Q1O2 --> Q1O3["⋈ Booking on trip_id"]
    Q1O2 --> Q1OP["π passenger_id, full_name: Passenger"]
    Q1O3 --> Q1O4["⋈ Route and Trip on route_id"]
    Q1O3 --> Q1OB["π booking_id, passenger_id, trip_id, seat_no, fare: σ CONFIRMED Booking"]
    Q1O4 --> Q1OR["π route_id, route_code: σ owner=Islamabad Route"]
    Q1O4 --> Q1OT["π trip_id, route_id, departure_at: σ completed AND departure in half-open week Trip"]
    Q1O7 --> Q1OM["π booking_id, operation_kind, amount: σ SUCCEEDED Payment"]
```

The SQL rewrite expresses the grouped payment lookup using OUTER APPLY; it is
logically representable as the outer join to grouped payments above. Primary-key
dimension joins are one-to-one for each booking, so aggregating payments by that
key preserves the original booking grain. The successful-payment filter stays
**inside** the aggregate, on the optional side: moving it into the outer WHERE
would incorrectly discard bookings without successful payments. The COALESCE
preserves zero balances. Projection must retain all join/group/predicate keys;
dropping `booking_id`, for example, would invalidate the transformation.

### What the actual plans show

Baseline: `q1/correctness_only/baseline.sqlplan`.

- Trip node 10 is a clustered scan, producing 84 date-matching trips. Route
  node 11 uses the existing PK seek and owner predicate; their nested-loop join
  yields 28 qualifying trips.
- Booking node 12 scans the clustered table and returns 90,000 confirmed rows
  to a hash join. Passenger node 13 uses PK lookups. Payment node 14 scans
  126,000 rows; a hash join and wide grouping finish the result.
- The result estimate is 56.309 rows; actual returned rows are 504. SQL Server
  already pushed predicates and reordered joins relative to the initial logical
  tree. The conceptual initial tree was never claimed to be a materialized
  sequence of full intermediate tables.

Rewrite alone: `q1/correctness_only/rewrite.sqlplan`. SQL Server chose parallel
work and an Index Spool (node 20) fed by the Payment scan. Worktable activity
raised logical reads to 343,246; the median wall time regressed to 333.141 ms.
This is an observed counterexample to “early aggregation is always faster.” It
is not evidence that 504 full Payment scans occurred: the saved plan shows the
spool and actual scan/execution counters, and the IO messages identify worktable
reads. No access method was forced.

Combined: `q1/with_candidates/combined.sqlplan`.

- Trip scan node 8 and Route seek node 9 still establish the 28-trip input.
- Booking node 10 seeks `IX_P6_Booking_TripStatus`, including its status key and
  required payload. Passenger node 11 still uses the existing clustered PK.
- Payment node 16 seeks `IX_P6_Payment_BookingStatus`; stream aggregate node 14
  computes each booking's amount. Nested loops replace the large scan/hash/spool
  work. The explicit range does not imply that a Trip date index exists.
- The final result estimate is 45.625, with 504 actual rows. Fresh index
  statistics/access paths improve cost while the output cardinality estimate
  remains imperfect. Better performance is not proof that every estimate improved.

The index-only statement already achieves almost the same 3,455 reads and
17-ms median server elapsed as the combined statement. Do not attribute that
gain entirely to the non-index rewrite. Raw runtime node CPU includes descendant
work and repeated executions; the JSON preserves those scopes instead of adding
operator timings together as an invented total.

## Q3: successful-refund existence

Initial conceptual formulation: for every cancelled booking, evaluate a
correlated count of successful refunds and keep count > 0.

```mermaid
flowchart TD
    Q3I0["τ booking_id / π requested booking fields"] --> Q3I1["σ correlated refund_count > 0"]
    Q3I1 --> Q3I2["dependent COUNT aggregate per outer booking"]
    Q3I2 --> Q3IB["σ booking_status=CANCELLED Booking"]
    Q3I2 --> Q3IP["σ payment.booking_id=outer booking_id AND REFUND AND SUCCEEDED Payment"]
```

The optimized logical expression is a semijoin. It retains one booking even when
several successful partial refunds refer to it; a raw inner join without
deduplication would be an incorrect rewrite for that valid case.

```mermaid
flowchart TD
    Q3O0["τ booking_id / π requested booking fields"] --> Q3O1["⋉ on booking_id: existence, not count"]
    Q3O1 --> Q3OB["π needed booking fields: σ CANCELLED Booking"]
    Q3O1 --> Q3OP["π booking_id: σ REFUND AND SUCCEEDED Payment"]
```

### What the actual plans show

Both original COUNT and EXISTS, with only correctness indexes, have the **same**
physical shape: Payment clustered scan node 3, Distinct Sort node 2, Booking
clustered scan node 4, and Merge Join / logical Inner Join node 1. SQL Server
normalized existence using distinct refund booking keys before the join. This
is semijoin-equivalent logic, not a claim that the baseline XML literally labels
its join “Left Semi Join.” The baseline estimate is 921.249 versus 6,000 actual
result rows. Both variants read 3,571 pages at the median.

With the filtered successful-refund index, both variants use a Merge Join whose
logical operator is **Left Semi Join** (node 0). Its ordered refund Index Scan
(node 2) emits exactly 6,000 rows and removes the distinct sort; Booking still
uses a clustered scan (node 1). Median reads fall to 1,782. This is an index scan
of a small eligible subset, not a point seek falsely claimed to be faster.

The filtered index's 100%-sampled statistics estimate its 6,000 rows correctly,
but the join estimates only 866.706 final rows. The CE does not infer the
cross-table business invariant “a successful refund implies cancellation” from
our procedural trigger. Fresh statistics cannot by themselves represent every
cross-table correlation. The Booking scan can stop once the merge needs no more
rows: its 19,994 emitted rows are a consumed operator count, not evidence that
the actual table lost any of its 20,000 cancelled bookings.

## Isolated stale versus updated statistics

`statistics_setup.sql` copies all 120,000 bookings into `qp6.StatisticsBooking`,
with its own clustered booking key and non-covering passenger index. FULLSCAN
builds the histogram; NORECOMPUTE applies only to that lab index statistic.
Nothing disables automatic statistics for the real database or base tables.

The initial passenger-71 predicate estimates and returns 96 rows. A controlled
UPDATE changes only the copied rows with IDs 1–20,000 to passenger 71. Original
rows and total copied row count remain unchanged; the distribution changes.
The lab statistic records 20,000 modifications while retaining its old histogram.
An identical OPTION(RECOMPILE) is used in every stage to isolate statistics from
cached-plan reuse; it requests fresh costing, not a particular physical plan.

| Same post-shift data | Stale histogram | FULLSCAN-refreshed histogram |
| --- | ---: | ---: |
| Estimated output rows | 96 | 20,080 |
| Actual output rows | 20,080 | 20,080 |
| Logical reads, median | 61,572 | 614 |
| Server CPU ms, median | 57 | 23 |
| Server elapsed ms, median | 61 | 23 |
| Client wall ms, median | 269.623 | 261.332 |

The stale plan uses a passenger Index Seek plus repeated clustered key lookups
under nested loops, underestimating rows by about 209×. Refreshed statistics
produce a clustered scan with an accurate 20,080 estimate. Reads improve 99.00%
and server elapsed improves 62.30%; client wall improves only 3.08% because
transferring/fingerprinting 20,080 rows dominates that scope. Reporting only the
server gain as end-to-end gain would be misleading. The stale and refreshed
result hashes match exactly. The initial 96-row stage is not used as a fair
elapsed-time comparator because it returns a different result size.

All three genuine plans, DBCC SHOW_STATISTICS headers/histograms, last-update
times, row/sample counts and modification counters are retained under
`evidence/phase6_experiments/statistics/`. The entire lab table/statistics object
is removed afterward. [Microsoft's UPDATE STATISTICS reference](https://learn.microsoft.com/en-us/sql/t-sql/statements/update-statistics-transact-sql)
documents FULLSCAN and per-statistic NORECOMPUTE; database-wide settings are
unchanged here.

## Viva checks

1. Identify a selection pushed to each leaf and explain the optional-payment
   filter that must not be pushed into the outer WHERE.
2. Compare a conceptual semijoin with the baseline distinct-sort/inner-merge
   implementation and the indexed left-semi-merge implementation.
3. Point to the actual Index Spool and IO messages explaining the rejected Q1
   rewrite instead of assuming the written SQL dictates execution order.
4. Explain why fresh input statistics improve access-path costing yet leave
   cross-table state correlations unmodelled.
5. Use one actual plan's lookup execution count when comparing total rows with
   per-execution estimates; explain NULL counters on deferred Compute Scalars.
