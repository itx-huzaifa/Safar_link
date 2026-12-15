# Phase 6 — indexing, query processing and optimization

**Phase 6 is finalized** using the existing measurements and the team's supplied
assignment sections 3.2–3.6 and workload assumption: **2,000 trip searches/sec :
150 hold attempts/sec**, or **13.33:1** for those two operation classes only.
The final numbered matrix records the configuration-based hash-partitioning
qualification explicitly. All eighteen correctness indexes remain; no additional
live index is retained. Historical-report gains do not establish benefit for
the stated trip-search traffic. The wide history index is limited to future
demand-validated reporting, with a measured break-even calculation and explicit
frequency assumptions. No experiment or full test suite was rerun to finalize.

Read [optimizer/algebra analysis](phase6_optimizer.md),
[index/hash/write-cost analysis](phase6_indexes.md), and the
[requirement coverage matrix](phase6_coverage.md).

Finalization-only commands reuse the collected results and do not contact the
databases or execute tests:

```bash
python -m query_optimization.decision --profile query_optimization/case_profile.json
python -m query_optimization.report --reuse-analysis --ablation-dir evidence/phase6_ablation
git diff --check
```

## Baseline and measurement design

The baseline is the real group-3 dataset: 821,184 application records, including
120,000 SQL bookings and 126,000 SQL payment operations. It is not an unindexed
heap benchmark. `query_optimization/correctness_indexes.json` records all eighteen
original PK, alternate-key and filtered uniqueness indexes from the live catalog;
`evidence/phase6_preflight.json` records their flags and SQL configuration.
Those indexes are never dropped or disabled. Five separately named nonunique
candidate indexes are the only base-table indexes the harness creates/drops.

SQL Server is Developer Edition 2022, version 16.0.4225.2, compatibility level
160. Automatic statistics creation and synchronous updates are enabled; RCSI is
off. Per-session SET options are identical across compared variants. No shared
cache flush, server memory change, plan guide, forced join, FORCESEEK, forced
index hint or Query Store plan forcing is used. Unrelated containers continue
running, so these are measurements on a shared development host, not an isolated
hardware performance guarantee.

Each query has a two-by-two experiment:

| Index state | Original statement | Non-index rewrite |
| --- | --- | --- |
| Original 18 only | Baseline | Rewrite only |
| Query-specific candidate bundle | Index only | Combined |

Every variant has one untimed warm-up, a **separate actual-plan capture**, then
seven timed executions. Original/rewrite order reverses each round within an
index state. Creating an index naturally invalidates affected cached plans;
warm-up excludes that first execution from the median. No statement hint is
added to steer the five workload plans. Results are consumed and fingerprinted
in deterministic order. UUIDs, decimal scales and UTC datetimes are normalized
for comparison; row counts **and** every returned value must agree in all four
variants and all repeated samples.

`SET STATISTICS XML ON` captures actual plans, including runtime counters; an
estimated-only XML document is rejected. IO/TIME messages are collected through
the driver's message handler. CPU/elapsed execution messages are separated from
parse/compile messages. Client wall time includes driver work, transfer and
Python result fingerprinting; it is not API latency or exclusive engine time.
The server's integral-millisecond CPU/elapsed medians are also retained. Zero
means below that resolution, not zero work; percentages for zero elapsed medians
are suppressed. Physical reads were zero at the median for these warm runs.

Plan serialization is excluded from timing medians. The saved plan executions
have their own measurements and need not equal the median execution. Most
expensive operator reports include estimated local cost derived from subtree
cost differences and observed **inclusive** per-node CPU. Cost units are not
milliseconds, and inclusive node times cannot be added to get query time.
Missing runtime counters are NULL rather than falsely measured zero.

## Five workload statements and strategies

| Query | Business access pattern | Non-index strategy | Candidate indexing strategy |
| --- | --- | --- | --- |
| Q1 | Joined booking/passenger/route/payment detail for Islamabad's completed departure week | Half-open departure bounds and per-booking payment aggregation before the wide result | Cover Booking by `(trip_id, booking_status)` plus Payment by `(booking_id, payment_status)` |
| Q2 | Monthly charges/refunds/attempts by regional route owner | Replace YEAR/MONTH predicates with date bounds; aggregate by booking before joining dimensions | Cover the settlement-date range |
| Q3 | Cancelled bookings with at least one successful refund | Express existence using EXISTS rather than correlated COUNT > 0 | Small filtered successful-refund index ordered by booking ID |
| Q4 | Latest twenty detailed bookings for hot passenger 71 | Filter then TOP with deterministic date/ID ordering rather than window numbering | Cover `(passenger_id, created_at DESC, booking_id DESC)` |
| Q5 | Seven-day payment settlement audit | Replace DATEDIFF-on-column with equivalent half-open bounds | Cover `(settled_at, payment_id)`, including returned payment attributes |

The ten primary SQL bodies and four component-ablation bodies are under
`query_optimization/sql/q[1-5]_*`. Q2 adapts the
Phase 5 monthly cash-flow pattern; other statements target complementary booking
and payment access needs. Every query has at least one non-index strategy and
one index strategy, measured individually and together. All result-equivalence
checks passed. Actual returned row counts are 504, 3, 6,000, 20 and 2,118.

## Actual seven-run medians

Wall times below include result transfer/fingerprinting. Raw runs, CPU, elapsed,
IO by table, result hashes and parsed operator/cardinality/statistics data are
in each `evidence/phase6_workload/q*/.../measurements.json`.

| Query | Baseline wall ms | Rewrite only ms | Index only ms | Combined ms | Combined wall improvement |
| --- | ---: | ---: | ---: | ---: | ---: |
| Q1 | 62.600 | 333.141 | 35.576 | 35.294 | 43.62% |
| Q2 | 64.023 | 52.064 | 67.050 | 40.268 | 37.10% |
| Q3 | 113.781 | 117.726 | 100.521 | 81.767 | 28.14% |
| Q4 | 28.749 | 28.860 | 4.967 | 4.559 | 84.14% |
| Q5 | 131.284 | 112.512 | 58.392 | 44.434 | 66.15% |

| Query | Baseline → combined reads | Read reduction | Server CPU ms | Server elapsed ms |
| --- | --- | ---: | --- | --- |
| Q1 | 5,332 → 3,455 | 35.20% | 51 → 16 | 52 → 17 |
| Q2 | 2,971 → 1,190 | 59.95% | 61 → 38 | 62 → 38 |
| Q3 | 3,571 → 1,782 | 50.10% | 48 → 28 | 49 → 28 |
| Q4 | 1,749 → 3 | 99.83% | 24 → 0* | 24 → 0* |
| Q5 | 1,823 → 20 | 98.90% | 55 → 4 | 57 → 4 |

`*` Below the server's millisecond resolution; use measured client wall time and
logical reads rather than claiming an exact 100% engine-time improvement.

| Baseline | Estimated statement result rows | Actual returned rows | Expensive estimated operators in the captured baseline |
| --- | ---: | ---: | --- |
| Q1 | 56.309 | 504 | Payment/Booking clustered scans and hash matching |
| Q2 | 1.30259 | 3 | Payment/Booking clustered scans and sorting |
| Q3 | 921.249 | 6,000 | Payment/Booking scans and distinct sorting |
| Q4 | 28.5395 | 20 | Booking clustered scan and sorts |
| Q5 | 2,386.86 | 2,118 | Payment clustered scan and sort |

All per-operator estimates, actual rows, rows read, execution counts and access
paths remain in the genuine XML and derived JSON. Estimates for a repeatedly
executed lookup are not compared blindly with its total rows across all calls.

## Rejected or unproven improvements

- Q1 rewrite alone **regressed 432.17% in wall time** and read 343,246 pages
  instead of 5,332. Its actual plan built an Index Spool; worktable activity
  dominates. Selection/aggregation heuristics alone do not guarantee a cheaper
  physical plan. Do not deploy that rewrite without its supporting access paths.
- Q2 index-only wall time regressed **4.73%** despite lower reads. The combined
  date/aggregation rewrite plus index performed better; fewer pages alone is
  not proof of lower elapsed time.
- Q3 COUNT and EXISTS produced identical plans within each index state. Their
  non-index rewrite has no demonstrated independent read benefit; the standalone
  wall regression was 3.47%. Differences between identical plans on this shared
  host should not be marketed as a separate optimizer improvement.
- Q4 window-to-TOP alone changed wall time by **−0.38%** with identical reads
  and CPU. The useful gain comes from the covering access path; the simpler TOP
  syntax is not independently faster in this baseline.
- The wide passenger covering index has a measured write penalty and no specified
  passenger-history demand in the peak proposal. It is rejected for the current
  live peak deployment and limited to demand-validated history reporting.

Additional seven-run ablations isolate the components bundled in Q1/Q2, and
each Q1 index individually, rather than assume the whole rewrite's benefit is
attributable to every change. All hashes match their control query:

| Ablation run | Median wall ms | Logical reads |
| --- | ---: | ---: |
| Q1 local control | 75.470 | 5,332 |
| Q1 date bounds only | 81.153 | 5,332 |
| Q1 aggregation only | 342.658 | 343,246 |
| Q1 booking-trip index only | 60.623 | 3,672 |
| Q1 payment-booking index only | 52.232 | 5,147 |
| Q2 local control | 60.797 | 2,971 |
| Q2 date bounds only | 45.460 | 2,971 |
| Q2 aggregation only | 63.676 | 2,943 |

These are a separate controlled run; compare with its local control rather than
mix its timings with the earlier main-run baseline. Q2's useful non-index effect
is mainly its date predicate: early aggregation alone is not faster. Q1's date
rewrite alone has no demonstrated benefit here. Index effects and rewrite
effects are not additive. Actual component plans/samples are retained under
`evidence/phase6_ablation/`.

All are actual measurements. The earlier aborted harness run under
`evidence/phase6/` is historical: result fingerprinting initially lacked UUID
support. Its partial Q1–Q3 measurements are not substituted for the completed
five-query run.

## Reproduction and preservation

Use the initialized Phase 1–5 environment and preserved seed-3 artifacts. Do not
run application writers or integration fixtures concurrently with benchmarks.
Choose a fresh evidence path so earlier genuine evidence stays available:

```bash
python -m query_optimization.workload --repeats 7 --output evidence/current_phase6/workload
python -m query_optimization.ablation --repeats 7 --output evidence/current_phase6/ablation
python -m query_optimization.experiments --repeats 7 --output evidence/current_phase6/experiments
python -m query_optimization.experiments --write-plans-only --output evidence/current_phase6/experiments
python -m query_optimization.decision --profile query_optimization/case_profile.json --measurements evidence/current_phase6/experiments/write_tradeoff/write_tradeoff.json --output evidence/current_phase6/index_decision.json
python -m query_optimization.report --workload-dir evidence/current_phase6/workload --experiments-dir evidence/current_phase6/experiments --ablation-dir evidence/current_phase6/ablation --decision-file evidence/current_phase6/index_decision.json --output evidence/current_phase6/summary.json
SAFARLINK_INTEGRATION=1 python -m pytest -q --tb=short -o junit_family=xunit1 --junitxml=evidence/current_phase6/tests.xml
python -m scripts.verify_programming --tests-xml evidence/current_phase6/tests.xml --output evidence/current_phase6/preservation.json
git diff --check
```

The workload removes only its named nonunique candidates, then restores any
previously approved Phase 6 set. Isolated experiments use ownership-marked schema
`qp6` in **the existing safarlink database**; no database, filegroup, volume or
service is added. Normal completion drops all lab tables, partition scheme,
partition function and schema. If a process is interrupted, inspect first and
use `python -m query_optimization.experiments --cleanup`; it refuses an unowned
schema or unknown table. It never deletes original rows or correctness indexes.

The final `retained_indexes.json` explicitly lists **zero retained candidate
indexes**, with an operation-aware decision for each. `python -m
query_optimization.indexes --apply` only creates the measured, explicitly listed
retained set; it is not an automatic recommendation engine. Phase 5 catalog tests
now preserve the exact eighteen-index baseline while allowing only that explicit
whitelist. Unknown/unapproved indexes still fail validation.

The final suite passed **157 tests in 49.55 seconds**: the original 148 plus nine
measurement/parser/safety cases. All **63 dataset checks** passed and the original
**821,184 records** remain intact. The cleanup record shows no lab schema or
partition objects and exactly eighteen original indexes. Additional isolated
write plans were captured separately from the medians. Historical SQL plans and
sample timings are never synthesized, and no commit/push is performed.
