# Phase 6 — assignment source and workload assumption

The team supplied the following exact requirements in this conversation on
2026-12-15. These are the source for the final numbered coverage matrix.

**3.2** Write at least 5 queries covering join, aggregation, subquery, top-N and
range search. Capture baseline execution plans (EXPLAIN, EXPLAIN ANALYZE,
EXPLAIN PLAN or SHOWPLAN) and identify the most expensive operators.

**3.3** For two queries, explain how the optimizer processed them: relational
algebra tree, heuristic rules applied (push selection and projection down),
cost-based choices (join order, join method, access path) and the role of
statistics. Show the effect of stale versus updated statistics once.

**3.4** Optimize every query with at least 2 strategies, of which at least one
is not an index (rewrite, partitioning, materialized view, denormalization).
Measure before and after.

**3.5** Create B-Tree (B+ Tree) indexes for at least 3 access patterns. Compare
with a hash index, or hash partitioning if your DBMS has no hash index, for
equality lookups. Estimate index height and fan-out for your data size.

**3.6** Find one index that helps reads but should be rejected or limited.
Prove it with measured write cost against the read gain, using your read:write
ratio.

The original SafarLink proposal specifies **2,000 trip searches/sec** and
**150 seat-hold attempts/sec** during peak Eid traffic. The team authorized this
as the documented operation-level workload assumption: **13.33:1**, with
**93.02% reads / 6.98% write attempts**. It covers only those two operation
classes, not the complete workload, successful INSERT/UPDATE rates, logical page
reads or physical I/O. Passenger-history, confirmation, refund and audit request
frequencies were not supplied.

The team directed finalization using existing measurements, without repeated
experiments or an unnecessary full test run. Finalization therefore performs
only arithmetic/model validation and documentation/manifest updates. Existing
plans, timings and test results retain their original provenance.
