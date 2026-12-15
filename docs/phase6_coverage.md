# Phase 6 — final assignment coverage, 3.2–3.6

The [exact requirements and authorized workload assumption](phase6_requirements.md)
were supplied by the team. Scope remains limited to these five sections.

| Section | Required coverage | Implementation and genuine evidence | Result |
| --- | --- | --- | --- |
| **3.2** | Five query classes; baseline plans and expensive operators | Q1 join, Q2 aggregation, Q3 subquery, Q4 Top-N, Q5 date range. Actual `.sqlplan` files and operator estimates/runtime counters, raw IO/CPU/time and seven-run medians in `evidence/phase6_workload/`; result rows 504/3/6,000/20/2,118. | Covered |
| **3.3** | Two optimizer explanations and one stale-statistics demonstration | Q1/Q3 initial/optimized conceptual algebra trees, legal pushdowns, actual join order/method/access paths, cardinality and statistics in [optimizer analysis](phase6_optimizer.md). Isolated stale/refreshed experiment: estimate 96 versus actual 20,080 becomes 20,080; reads 61,572 → 614 with identical results. | Covered |
| **3.4** | Two strategies per query, including a non-index strategy; before/after measurements | Every query has baseline/rewrite/index/combined variants. Date/aggregation components and individual Q1 indexes have additional ablations. All full-result hashes match. Regressions and identical-plan cases are reported, not hidden. See `phase6_workload/`, `phase6_ablation/` and [measurements](phase6.md). | Covered |
| **3.5** | Three B+ tree patterns; equality comparison with hashing; height/fan-out | Five actual nonclustered B+ trees covering trip/status, booking/payment, refund subset, passenger/date and settlement range. Observed depths/pages and separately estimated heights/fan-outs. Equivalent 120,000-row B+ tree versus genuinely hash-partitioned heap, with one of 64 partitions accessed; 3 versus 16 reads/probe. | Covered with the deployment qualification below |
| **3.6** | An index helping reads but rejected/limited using measured write cost and read:write ratio | Wide passenger-history index: read 16.238 → 2.496 ms; committed update batch 116.716 → 514.796 ms; +19.57 MiB. Proposal ratio is 2,000 trip searches : 150 hold attempts, not history reads : status updates. Explicit zero credited history-demand assumption for that limited mix; update-only break-even H/U=0.001448456 and 150-update sensitivity H=0.21727/sec. Final decision: exclude from the live peak deployment; limit reconsideration to demand-validated history reporting. See `case_profile.json`, `phase6_index_decision.json` and [index analysis](phase6_indexes.md). | Covered |

**3.5 qualification:** SQL Server Developer 2022 supports memory-optimized hash
indexes, but this database has no required memory-optimized filegroup. The
comparison uses the genuine hash-partitioning alternative permitted in the
original Phase 6 task. Enabling native hash storage would leave a last-container
filegroup that SQL Server 2022 cannot remove cleanly under the preservation
constraints. It is not claimed that SQL Server has no hash-index feature, or
that this experiment benchmarked one. An instructor applying the phrase “DBMS
has no hash index” literally should review this documented configuration-based
substitution; the evidence does not conceal that distinction.

All eighteen correctness indexes remain; **zero additional live indexes** are
retained. Every candidate's workload-specific decision is recorded in
`query_optimization/retained_indexes.json`. Lab objects were removed. Existing
validation remains **157 passing tests**, **63 integrity checks**, **821,184
original records**, and eleven healthy containers. These results were reused,
not relabeled as new executions during finalization. No further experiments,
full-suite run, database/configuration changes, commit or push were performed.
