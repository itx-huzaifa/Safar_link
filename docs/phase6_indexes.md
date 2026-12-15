# Phase 6 — B+ trees, hash partitioning and index trade-offs

## Implemented B+ tree access patterns

All candidates are ordinary SQL Server nonclustered **rowstore B+ trees**. They
are additional access paths, separate from the original eighteen indexes needed
for uniqueness/PK/seat/payment correctness. They were actually created, used in
plans, inspected through page-level metadata and removed after their experiments.

| Candidate | Meaningful access pattern | Observed depth | Observed pages | Estimated fan-out / height |
| --- | --- | ---: | ---: | --- |
| `IX_P6_Booking_TripStatus` | Bookings for a trip/status, covering route-report payload | 3 | 1,155 | 192 / 3 |
| `IX_P6_Payment_BookingStatus` | Payment balance inputs for one booking/status | 3 | 933 | 192 / 3 |
| `IX_P6_Payment_Refund` | Ordered successful-refund booking keys, filtered to 6,000 rows | 2 | 33 | 245 / 2 |
| `IX_P6_Booking_PassengerRecent` | Passenger equality followed by latest date/ID order | 3 | 1,592 | 202 / 3 |
| `IX_P6_Payment_Settled` | Date ranges in settlement/ID order with covered audit attributes | 3 | 931 | 253 / 3 |

The actual key/include/filter definitions are in `query_optimization/indexes.py`.
At least three distinct patterns are demonstrated; an equality/ordered-prefix
tree is not mislabeled as a hash structure. The compact refund index covers a
small subset, whereas the detailed passenger index has a larger maintenance
surface. No uniqueness constraint is added or removed by these candidates.

### Estimated height versus observed depth

The harness uses `sys.dm_db_index_physical_stats(...,'DETAILED')` only on the new
indexes, recording every level's page count, record count, average record size,
fill and depth. Column metadata records key byte limits, descending order and
included columns. The observations are saved with each workload entry. Microsoft
defines `index_depth` as the observed number of index levels in the
[physical-statistics DMV](https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-db-index-physical-stats-transact-sql).

The **separate theoretical estimate** uses 8,192-byte pages, a 96-byte header and
two-byte slots. The page/header sizes follow the
[SQL Server page architecture](https://learn.microsoft.com/en-us/sql/relational-databases/pages-and-extents-architecture-guide).
For a nonclustered nonunique index, an implicit eight-byte clustered bigint
locator is counted when that table's clustering key is not already declared in
the index key. It must be `payment_id` for Payment, not merely any column ending
in `_id`.

```text
usable page bytes ≈ 8192 - 96
F ≈ floor(usable / (maximum declared key bytes + implicit locator
                    + 6 child-pointer bytes + 9 assumed record overhead + 2 slot))
leaf capacity ≈ floor(usable / (observed average leaf-record bytes + 2 slot))
L ≈ ceil(record count / leaf capacity)
height ≈ 1                         if L <= 1
         1 + ceil(log_F(L))         otherwise
```

The nine-byte branch overhead is an explicit approximation, not a measured
engine-format constant. Maximum variable key lengths, NULL maps, separator
compression, fill, and splits affect actual occupancy. Included columns affect
leaf record size, not declared branch key width. Actual nonleaf records/page
are also retained; they are not confused with theoretical maximum fan-out. The
estimated heights happen to match the observed depths here; that does not make
the fan-out estimates exact.

## Equality comparison with genuine hash partitioning

Live capability checks reported Developer Edition 2022 with IsXTPSupported=1,
but only the ordinary PRIMARY filegroup exists. A memory-optimized table would
require a memory-optimized filegroup/container. SQL Server 2022 cannot remove its
last such container/filegroup afterward, even when all in-memory tables are
dropped; that cleanup capability starts with SQL Server 2025. See
[Microsoft's container-removal documentation](https://learn.microsoft.com/en-us/sql/relational-databases/in-memory-oltp/memory-optimized-container-filegroup-removal).
The experiment therefore avoids that lasting database configuration change and
uses the task's allowed **genuine hash-partitioning alternative**.

`hash_setup.sql` creates an isolated heap on a partition scheme in the **same
safarlink database**, with a persisted integer `hash_bucket = booking_id % 64`.
A partition function routes the hash output to 64 PRIMARY partitions. This is
hash partitioning implemented with SQL Server's native range-partition machinery
over the hash output; it is neither range partitioning on the original booking
ID nor a memory-optimized hash index. No HASH JOIN hint or B+ tree on `hash_bucket`
is used to pretend to be hashing.

The companion heap has a unique nonclustered covering B+ tree on booking ID.
Both copies contain all 120,000 original key/payload rows. Ordered full-result
hashes match before timing. Hash storage has an extra persisted bucket column;
storage results expose that difference rather than claiming byte-identical
layouts. Each bucket contains exactly 1,875 rows in this dataset.

Single equality SQL supplies both `booking_id=71` and the computed bucket 7 for
the hash copy. Its actual plan shows **one partition accessed**, then a heap
Table Scan inside that bucket. The tree copy uses an Index Seek. Lack of an
intra-bucket index means the hash alternative still scans about N/64 rows, so
it must not be described as O(1) lookup inside the bucket. A caller omitting the
bucket predicate may lose partition elimination; global ordered/range retrieval
also differs from the B+ tree's natural key order.

Seven alternating runs each execute 256 deterministic equality probes. Single
probe XML capture is separate: turning XML on for all loop iterations would
distort the batch substantially.

| Actual median | Covering B+ tree | Hash-partitioned heap |
| --- | ---: | ---: |
| Batch wall ms / 256 probes | 31.216 | 101.946 |
| Amortized wall ms per probe | 0.12194 | 0.39823 |
| Logical reads per probe | 3 | 16 |
| Payload rows / checksum agreement | 120,000 / matched | 120,000 / matched |

The amortized wall values include loop/instrumentation overhead, not production
single-request latency. Per-statement TIME messages are retained but not claimed
to be exclusive whole-batch CPU. The B+ tree is the better measured equality
path **for these two implementations**; this says nothing fabricated about the
performance of an untested memory-optimized hash index. Actual per-layout storage,
tree levels and partition counts are in `hash_comparison.json`. All hash/tree
copies, scheme and function were removed.

## Read benefit versus write overhead

The candidate is the wide passenger-history covering index. A copy of all
120,000 bookings has just its own clustered booking key. It has no authoritative
business triggers/FKs: the purpose is physical maintenance cost, not business
procedure throughput. Original bookings are never updated. Temporary HELD and
CONFIRMED labels on this historical copy do not represent new real allocations
or a claim that its artificial workflow validates against the live trip dates.

The read is the same latest-twenty detail request, returning identical payloads
with/without the covering index. The write commits a status/confirmation-time
update on 20,000 copied rows. State reset happens outside timing. Each layout
warms the same physical transition, then resets, so one is not unfairly charged
for only its first allocation/split while the other uses warmed pages. Layout
order alternates across seven rounds; original records and shared caches are
left alone. Additional real UPDATE plans are captured separately from medians.

| Median measure | Without candidate | With candidate |
| --- | ---: | ---: |
| History read wall ms | 16.238 | 2.496 |
| History read logical reads | 1,634 | 3 |
| 20,000-row committed update wall ms | 116.716 | 514.796 |
| Update logical reads | 274 | 127,797 |
| Updated rows/sec, batch-amortized | 171,355.72 | 38,850.34 |
| Additional index reserved bytes | 0 | 20,520,960 |

The read improves 84.63%, while update wall time rises **341.07%** and batch
throughput falls **77.33%**. Index reservation is about **19.57 MiB** after the
warmed updates. This is measured write overhead, not a claim that the full
seat/payment procedure can sustain either row rate. Its locks, triggers,
single-row log commits and workload mix differ.

For matching operation units, the measured proxy model is:

```text
read saving = 16.237707 - 2.496183 = 13.741524 ms per history request
extra write cost = (514.796047 - 116.716268) / 20000
                 = 0.019903989 ms per updated row (amortized)
retain if R * 13.741524 > W * 0.019903989
break-even R/W ≈ 0.001448456, about one history read per 690 row updates
```

### Applying the documented proposal without conflating operations

The team supplied the original proposal rates: **2,000 trip searches/sec** and
**150 seat-hold attempts/sec**. This is **13.33:1**, or **93.02% reads / 6.98%
write attempts**, for those two operation classes only. It is a documented
assumption, not measured peak throughput, physical I/O, successful holds or a
complete workload mix. Source and units are preserved in
`query_optimization/case_profile.json` and `phase6_requirements.md`.

The wide index leads on **passenger_id**, then creation date/booking ID. Its
measured read benefit is a passenger-history request. The stated trip searches
do not establish demand for that request or a measured selective access benefit
from this key. Successful hold INSERTs and later confirmation/cancellation/expiry
updates maintain the index, including its lifecycle INCLUDE columns. A hold can
also expire an older claim, so its maintenance cannot simply be counted as one
known UPDATE. Failed attempts need not insert a booking. No insertion benchmark
was collected, and the status-update experiment cannot be relabeled as one.

Let H be **additional history requests/sec**, U be qualifying lifecycle row
updates/sec, I be successful hold INSERTs/sec, and cI be the unmeasured extra
insertion cost. The operation-aware proxy model is:

```text
H * 13.741524 > U * 0.019903989 + I * cI
```

H, U, I and cI are unspecified. The final deployment decision explicitly credits
**H=0 within the two-operation proposal**: unspecified history demand earns no
claimed benefit. This is a conservative decision assumption, not a claim that
the complete application never reads history. In particular, substituting
2,000 for H would falsely credit trip searches with the unrelated Top-N gain.
Comparing 13.33 directly with 0.001448456 would also equate hold attempts/INSERTs
with measured status updates and therefore cannot justify retention.

For sensitivity only, suppose U=150 (one status-row update per hold attempt) and
ignore cI. Then the update penalty is **2.98560 aggregate wall-ms/sec**, and the
required H is **0.21727 history requests/sec**, about **13.04/minute**. This is
an explicitly hypothetical scaling of batch-amortized measurements, not actual
hold overhead, CPU demand or production TPS. With different U, the update-only
break-even remains H/U=0.001448456; insertion cost and compensating workflow
benefits require their own evidence before a production cost claim.

**Final 3.6 decision:** reject this wide index on the live Eid booking path;
limit reconsideration to a demand-validated passenger-history reporting workload.
It demonstrably improves that read, but the proposal supplies no frequency for
it, while the measured status-update penalty is substantial and storage grows
19.57 MiB. Validate actual H, lifecycle rates and insert/workflow cost before
installing it for a broader workload. This limitation resolves the assignment's
decision; it is not missing context or a claim that the index is universally bad.

Recompute the final decision from existing evidence, without running SQL:

```bash
python -m query_optimization.decision --profile query_optimization/case_profile.json
```

The evaluator keeps the operation-level ratio separate from the H/U break-even,
includes the full insertion-cost unknown, and labels the 150-update scenario.
The generic matching-unit evaluator remains available for separately sourced
history/update profiles; it is not used to misapply the proposal's rates.

### Final decisions for all candidates

| Index | Measured benefiting operation | Relevant maintenance | Final live decision |
| --- | --- | --- | --- |
| Booking trip/status | Historical joined booking-detail report; individual and paired gains captured | Hold INSERT; lifecycle status changes | Not retained for the defined peak mix. No measured trip-search benefit/report frequency establishes a need beyond the existing allocation indexes. |
| Payment booking/status | Booking-level financial lookup/report | Payment INSERT and settlement/status updates | Not retained now. Payment/trigger workflow may benefit, but its frequency and end-to-end maintenance/read benefit were not measured by a hold-attempt rate. |
| Successful refund subset | Refund-history existence/report | Successful refund insertion or settlement into the filter | Not retained. Keep as a measured reporting option; report/refund rates are unspecified in this proposal. |
| Passenger recent history | Latest twenty detailed passenger bookings | Hold INSERT and included lifecycle-column changes | Reject on the live peak path; limit to demand-validated history reporting using the cost model above. |
| Payment settlement range | Date-audit/monthly financial reports | Payment insertion and settlement-date changes | Not retained. Strong report gains alone do not establish demand or net benefit in the two-operation peak mix. |

All **eighteen correctness indexes are retained** regardless of optional report
costs: they enforce existing keys, active-seat exclusivity and payment idempotency.
**Zero additional live indexes** remain installed. Candidate definitions and
measured gains remain available for controlled reporting use; “not retained” is
a scoped deployment decision, not a denial of those measured gains. No speculative
reporting database/service was introduced. The final manifest records the same
decision for every candidate.

## Viva checks

1. Identify key-prefix equality, date ordering and INCLUDE payload in an actual
   B+ tree plan; explain why a filtered index scan can be useful without a seek.
2. Calculate one estimated height and contrast it with the observed DMV depth.
3. Show the hash expression, 64 native partitions and one-partition actual plan;
   explain why this is genuine hash partitioning but not a hash index.
4. Explain why rowstore storage, memory-optimized hash buckets and a physical
   Hash Match join are three different concepts.
5. Explain why 13.33 trip searches per hold attempt does not mean 13.33 history
   reads per status update. Reproduce the conditional break-even and the explicit
   zero-credited-history assumption without inventing unspecified frequencies.
