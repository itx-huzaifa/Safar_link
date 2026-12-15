# Phase 4 — deterministic synthetic dataset

The team supplied university **group number 3**. The generator requires an
explicit positive integer `--group-number`; no seed is inferred from a machine,
clock or environment variable. Faker **40.69.0**, locale `en_PK`, and a separate
`random.Random(group)` instance control names and varied attributes. UUIDv5
controls stable identifiers. Dates are fixed: a historical timetable starts on
2024-09-01, with an explicit 2026-01-01 UTC snapshot. Timings and database
ROWVERSION values are runtime metadata, not part of deterministic content.

## How to reproduce

Use the existing virtual environment, private `.env`, pinned images and eleven
services from Phases 1–3. Do not run another loader, schema fixtures or application
writers concurrently with a load or verification. No application business APIs
exist yet. Commands below are run from the repository root:

```bash
python -m pip install -r requirements.txt
python -m scripts.prepare_env
python -m scripts.start_infrastructure
python -m scripts.initialize_schema
python -m data_generation.generate --group-number 3
python -m data_generation.measure --output evidence/current_before.json
python -m data_generation.load --evidence evidence/current_load.json
python -m data_generation.verify --output evidence/current_dataset.json
SAFARLINK_INTEGRATION=1 python -m pytest -q --junitxml=evidence/current_tests.xml
python -m data_generation.measure --output evidence/current_after.json
python -m scripts.verify_infrastructure --output evidence/current_infrastructure.json
git diff --check
```

Generation refuses an existing output directory. After the first generation,
reuse its twelve immutable files and `manifest.json` for repeated loads. To
reproduce content independently, choose a fresh path **under the ignored output
directory**, e.g. `--output data_generation/output/recheck`, then supply the same
directory with `--input` to load/verify. Never remove volumes to rerun a phase.
All twelve artifact SHA-256 hashes are checked before database loading. Generation
manifests include counts, seed, Faker version, file sizes and measured elapsed time.

## Relationships and booking histories

| Entity/collection | Target |
| --- | ---: |
| Passenger | 50,000 |
| Bus | 120 |
| Terminal | 9 |
| Route | 15 |
| Route_Segment | 40 |
| Trip | 5,000 |
| Trip_Seat | 200,000 |
| Booking | 120,000 |
| Payment | 126,000 |
| Booking_Activity | 200,000 |
| Payment_Event | 100,000 |
| Passenger_Review | 20,000 |
| **Total** | **821,184** |

Names come from Faker's Pakistani locale. No real passenger source is used.
Emails use the reserved `.invalid` domain; phone values deliberately use the
non-routable `+999` synthetic prefix, avoiding possibly live Pakistani numbers.
Terminals use recognizable Pakistani locality names but synthetic terminal
addresses. Distances, fares and journey times are plausible teaching examples,
not operator timetables, verified road distances or real prices. All 120 coaches
have forty executive seats; no extra capacity field or performance index is added.

Each bus operates a fixed route, with departures at least nine days apart. The
fifteen routes each join two logical cities, with connected local/intercity
segments. Ten routes have three segments and five have two, giving forty total.
Every trip's duration equals its route's summed segment time. All trips have
completed by the fixed snapshot; the dataset contains historical holds, rather
than live holds that would expire whenever the instructor happens to run it.

Each trip has twenty-four bookings: eighteen confirmed, four cancelled and two
expired. The six released histories reuse seats 1–6; their release occurs well
before later confirmed claims. There are 90,000 confirmed allocations, 20,000
cancellations and 10,000 expirations. Each booking starts as a temporary hold;
confirmation is within its fifteen-minute deadline. Paid cancellations retain
their confirmation timestamp and get a later refund. Expirations release at the
deadline. A release flag cannot conceal an overlapping historical allocation:
the verifier checks complete allocation intervals as well as current active seats.

Each booking has one charge attempt. Confirmed bookings have one successful
charge equal to the agreed DECIMAL fare. Exactly 6,000 cancelled bookings also
have a successful charge and full refund; other cancelled/expired attempts fail
or are cancelled without taking money. Thus there are 126,000 authoritative
operations. Gateway names have a `SANDBOX_` prefix. Each provider/event pair is
unique in SQL. All refunds are positive DECIMAL amounts associated with the
same booking; successful refunds never exceed successful charges. No float
arithmetic or duplicate authoritative charges are used.

Mongo references use explicit SQL IDs. Regional ownership follows
`Booking → Trip → Route.owner_region`, including refunds and reviews. Source
versions are bound to the actual SQL Booking/Payment ROWVERSION during loading.
For these generated historical observations this is the **final source snapshot
version**, not a fabricated historical version or a replication cursor.

The booking activity archive includes every hold and a stratified sample of
80,000 valid terminal transitions. Payment events observe 80,000 distinct
operations, including all 6,000 refunds, plus 20,000 redeliveries. The archives
have specified sizes and are not complete financial ledgers; SQL remains the
authority. Reviews cover four distinct confirmed bookings on each completed trip,
with matching passenger/trip references and timestamps after arrival. Text,
ratings, moderation fields and details remain within the Phase 3 validators.

## Skew and irregular observations

The selected business key is `Passenger.passenger_id`, with all 50,000 passengers
participating. Every group of five bookings assigns two to the hot pool of 500
passengers and three to the other 49,500. The hot pool contributes exactly
48,000/120,000 bookings (40%). Activities preserve that ratio with 80,000/200,000
observations. The verifier independently joins actual Mongo booking references
to SQL passengers, ranks observed frequencies and measures the top 500 keys.
This does not concentrate 40% of seats on just 1% of buses or trips. Frequent
passengers travel over the full historical timetable; their confirmed journeys
are checked for overlaps. Colder passengers each appear at least once.

Every fourth booking activity is observed two days after its true SQL event;
the other activities arrive one second later. Files carry explicit observation
timestamps and delivery sequence numbers. Payment redeliveries have a distinct
observation `_id` and `delivery_id`, an existing observation's `duplicate_of`, and
the same SQL payment/provider/gateway event and amount. They do not add SQL rows.

The verifier measures late observations (delay >=24 hours), verified duplicate
deliveries, and hold observations arriving after later transitions. It counts
the **union of document IDs** over **all 821,184 rows/documents**, so overlapping
categories cannot inflate the percentage. The requirement is late, duplicate
**or** out-of-order records; no claim requires all three categories to be nonzero.
No intentionally broken foreign keys, validators, monetary balances or payment
identifiers are used to meet the irregularity target.

## Safe loading and interruption recovery

The loader initially requires all nine target tables and three target collections
to be empty. It does not adopt existing unmarked data, even if the counts look
right, and does not touch other databases or collections. A SQL database extended
property `SafarLink_Phase4` stores the group number, content fingerprint and table
checkpoints. It adds no tenth business table. A session application lock prevents
two cooperating loaders from running simultaneously.

SQL uses explicit deterministic identities without reseeding; insertion is in
foreign-key order with all constraints enabled. Each multi-row INSERT contains
at most 500 rows. A whole table and its checkpoint commit in the same transaction;
a failed table rolls back. Previously committed tables are preserved. Before
skipping them, the loader hashes every actual stored column, ordered by its key,
and compares the generated artifact. New rows cannot silently mingle with the
dataset. IDENTITY gaps left by schema tests do not affect deterministic IDs.

Mongo uses `insert_many` batches of up to 1,000 with majority write concern. A
rerun first rejects unknown keys, then compares each existing observation against
its complete expected document and inserts only missing observations. It never
uses replacement/upsert or deletion. An acknowledged prefix after interruption
is safe to resume with the identical artifacts. A different group, modified
artifact or changed stored data is refused for manual investigation. Keep the
manifest and private credentials; do not reset an ownership marker to force load.

SQL and Mongo do not share a transaction. An interrupted run can leave committed
SQL tables and a partial Mongo archive; it is not reported complete until all
counts and checks pass. Resume the same load command. These rules preserve other
data, while the initial empty-target precondition means this is a dedicated lab
dataset loader, not an import/merge tool for a populated booking application.

## Verification and evidence interpretation

`data_generation.verify` compares every SQL row and every Mongo document with its
artifact, scans all nine foreign-key relationships, runs DBCC CHECKCONSTRAINTS
individually for all 46 CHECK/foreign-key constraints,
checks trusted/enabled constraints, seat histories/capacity, route continuity,
bus and passenger schedules, payment balances/times and gateway uniqueness.
Independent checks then validate SQL/Mongo references, owner regions, source
versions, activity timestamps, duplicate-delivery references and review eligibility.
Every stored document is also checked against its JSON-schema validator.

The first database-wide DBCC invocation on SQL Server 2022 CU22 returned error
446 because its reporting expression mixed the database's default collation and
the deliberate BIN2 status/region collation. Constraint-scoped DBCC succeeded;
the verifier uses it for every constraint without altering any schema collation.
The original failed attempt is retained as historical troubleshooting evidence,
alongside the final successful verification.

Physical Mongo checks combine `$shardedDataDistribution` owned/orphan counts,
shard-key metadata, zone ranges and direct per-region counts on each shard primary.
Metadata alone is not accepted as evidence that documents reached the correct
shard. All three regions still run on one physical host. SQL Server and mongos
remain single points of failure. No failover or network partition is injected
during generation.

`data_generation.measure` reports SQL file allocation and used pages, per-table
reserved/used space including correctness indexes, Mongo logical/compressed/index
bytes per shard, and allocated blocks in all ten persistent volumes. Volume
measurements include all three replica copies, system databases, journals and
oplogs; application logical sizes should not be added to them again. Docker stats
snapshots are not peak measurements. No volume compaction or cache flushing is
performed to manufacture smaller numbers.

Actual run results and the thirty-minute reproduction assessment are recorded in
`evidence/phase4_summary.json` after validation. Raw generation artifacts remain
under the ignored output directory. Keep historical Phase 2/3 evidence unchanged.

## Captured seed-3 results

All twelve entity/collection counts match the target table above, for 821,184
records. The final verifier passed 63 checks in 38.59 seconds. Foreign-key orphans,
active seat collisions, overlapping seat histories, bus/passenger journey
overlaps, payment balance errors, cross-database reference errors and document
validation failures were all zero. All 46 constraint-scoped DBCC checks passed.
Live tests passed **96/96 in 8.06 seconds**; the default command passed nineteen
tests and skipped the 77 explicitly opt-in live cases. `git diff --check` and
`pip check` succeeded. An independent generation matched all twelve SHA-256
hashes; the loader rerun verified all existing SQL rows and 320,000 Mongo
documents while inserting zero records.

| Phase 4 stage | Measured seconds |
| --- | ---: |
| First generation | 14.07 |
| First full load, including parsing/hashing/constraints | 317.88 |
| Final full verification | 38.59 |
| Live test suite | 8.06 |
| Infrastructure initializer replay | 9.63 |
| Schema initializer replay | 0.74 |
| Loader replay with zero new records | 35.48 |

The top 500 passengers contributed 48,000 bookings and 80,000 activities, both
40.0%. The irregular-record union contained 50,000 late activities and 20,000
duplicate gateway observations: **70,000 / 821,184 = 8.5243%**. The measured
out-of-order hold count was zero; the late/duplicate categories meet the stated
disjunctive requirement without inventing additional anomalies.

| Mongo collection | Lahore/config shard | Islamabad shard | Karachi shard |
| --- | ---: | ---: | ---: |
| Booking_Activity | 66,680 | 66,672 | 66,648 |
| Payment_Event | 33,349 | 33,334 | 33,317 |
| Passenger_Review | 6,668 | 6,668 | 6,664 |

These are observed owned-document counts, independently checked against direct
primary reads by region. All orphan counts were zero. SQL booking ownership was
40,008 Lahore, 40,008 Islamabad and 39,984 Karachi; SQL remains physically central.
The complete regional table for all twelve entities is in the JSON summary.

Docker retained eight cores and 15.37 GiB allocated RAM; the host has 30.53 GiB.
The final host snapshot had 5.15 GiB available RAM and 20.62 GiB free disk
(use exact bytes in the summary for comparison). Container snapshots were 2.81
GiB before loading, 3.22 GiB during SQL loading, 4.79 GiB after loading and 4.74
GiB at the final capture. **4.79 GiB is only the highest captured snapshot**, not
a continuous peak measurement. Configured memory ceilings remain 7.375 GiB.

The ten project volumes grew from 2,087,628,800 to 2,893,000,704 allocated bytes
(about 1.94 to 2.69 GiB). Growth was 805,371,904 bytes, about 0.75 GiB. This
includes replicas, SQL log growth and Mongo journals/oplogs. SQL table reservation
including correctness indexes was 77,742,080 bytes. Mongo counters reported
144,002,389 logical primary bytes, 46,673,920 allocated collection bytes and
67,915,776 index bytes across the primaries; these are engine snapshots, not
additional amounts to add to volume usage. Exact file-level SQL usage and
per-container/per-shard metrics are retained in `phase4_resources_final.json`.

All eleven containers retained their IDs and had zero restarts/OOM kills. All
55 pre-infrastructure volumes were still present, along with the project's ten.
The seven previously running unrelated containers remained running. The final
sequential replica lag snapshots measured zero seconds for every member; this
does not establish a peak or percentile lag during the load.

## Instructor's thirty-minute requirement

The sum of separately measured generation, **first full insertion**, final
verification, live tests and initializer replays is **388.98 seconds / 6.48
minutes**. It leaves substantial room within thirty minutes on this host when
dependencies and pinned images are already available. It is not a single timed
fresh installation: infrastructure/schema measurements were idempotent replays
on the existing persistent cluster. Resource-capture overhead is excluded from
that stage sum. No existing volumes were deleted to create a timing experiment.

A cold clean-volume run including pip installation, image downloads and first
replica bootstrap is **unmeasured and cannot be certified under thirty minutes**.
Agree on the instructor's timing scope, have the pinned images/dependency wheels
available if permitted, and rehearse the documented commands in a separate clean
environment. Network download time can dominate even when data generation and
loading are fast. This is a scope limitation, not a fabricated clean-run result.
Forced process-crash recovery was also not injected; the implemented checkpoint
and missing-document paths support recovery, while a complete identical replay
was actually verified.

## Viva checkpoints

1. Explain why a released historical booking can share a seat but overlapping
   allocation intervals cannot; show the active-seat index and the interval check.
2. Join a Mongo payment delivery to SQL Payment, then Booking and Route; distinguish
   one financial operation from multiple gateway delivery observations.
3. Derive the 500 hot passengers and the 40% volume from observed counts, without
   substituting a percentage of shard keys or containers for business-key skew.
4. Explain why 50,000 late documents and 20,000 duplicate deliveries are evaluated
   against the entire dataset and why overlapping categories use a set union.
5. Reproduce hashes with the supplied group seed and pinned Faker version, then
   explain the separate roles of stable content, measured time and SQL ROWVERSION.
6. Explain partial-load recovery and the absence of cross-engine atomicity; do not
   claim that a SQL transaction commits Mongo documents.

References: [Faker reproducibility and patch-version pinning](https://faker.readthedocs.io/en/master/index.html#seeding-the-generator),
[MongoDB 8.0 physical shard distribution](https://www.mongodb.com/docs/v8.0/reference/operator/aggregation/shardeddatadistribution/).
