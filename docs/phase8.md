# Phase 8 — Distributed database experiments

Run the live experiments with `python -m distributed_testing.phase8`. The
runner adds uniquely named, schema-valid fixtures, removes them in `finally`,
checks the application row counts before and after, and restores any disrupted
project members/network. Actual machine-readable outputs are in
`evidence/phase8/phase8_results.json`; the preflight snapshot is
`evidence/phase8/infrastructure_before.json`.

## Results and interpretation

- **5.1 Fragmentation:** Passenger, Trip and Booking horizontal partitions
  reconstructed 50,000, 5,000 and 120,000 rows with no invalid or overlapping
  region assignment. Vertical projections for all three reconstructed every
  row using the repeated primary key. Derived Trip, Booking and Payment
  allocation totaled 5,000, 120,000 and 126,000 rows. These SQL fragments are
  measured projections/joins on one SQL Server; they are conceptual, not
  physically distributed. MongoDB collections are physically allocated by
  zone: each of the 200,000 activities, 100,000 payment events and 20,000
  reviews was found only on its corresponding Lahore/config, Islamabad or
  Karachi shard; the union is complete and disjoint.
- **5.2 Replication:** MongoDB documents use N=3 data-bearing replica members
  per regional shard; majority writes (W=majority); primary reads for
  correctness, with secondary reads only for explicitly stale-tolerant use
  (R=primary or selected secondary as stated). MongoDB replicates asynchronously
  from the primary oplog. The Booking_Activity probe's majority write took
  14.82 ms; the selected Islamabad secondary had the marker after 40 ms and
  measured 0 ms applied-wall-time lag at millisecond precision. This is one
  observation, not a lag bound. SQL entities are N=1 on the single SQL Server.
- **5.3 Distributed query:** A cross-region aggregation and a join of confirmed
  activity with successful charge events ran on all three shards. The
  measured join produced 17,501 Lahore, 17,488 Islamabad and 17,483 Karachi
  pairs. Ship-whole transferred 24,039,980 projected BSON bytes in 1.618 s;
  semijoin transferred 6,484,566 bytes in 1.402 s; fragment-and-replicate
  estimated 10,680,130 bytes. Results were equivalent. The 100 Mbps transfer
  scenario implies 1.923, 0.519 and 0.854 seconds respectively. These are
  payload-based calculations, not measured WAN transfer: all regions share one
  host, and protocol/TLS overhead is excluded.
- **5.4 Distributed transactions:** A MongoDB transaction committed one
  temporary activity document on each of the three shards in 69.637 ms. A
  controlled commit acknowledgement failure (`w=4` on a three-voter set)
  returned WriteConcernError 100, while inspection found all three writes
  committed. This demonstrates an uncertain client acknowledgement with an
  atomic observed outcome; it does not simulate a coordinator crash. Both the
  sharded transaction coordinator and classic 2PC use prepare/decision phases;
  classic 2PC can block if its coordinator/decision is unavailable, while
  MongoDB persists coordinator state and supports commit retries.
- **5.5 Failure/partition:** Stopping one Islamabad secondary still allowed a
  majority write (20.55 ms); its recovery returned the set to 3 healthy
  members. The controlled Karachi partition isolated all three logical-site
  containers while keeping their replica network connected. Karachi reads and
  majority writes through mongos failed; one write's outcome was uncertain to
  the caller but was present after healing. The unaffected-region read also
  timed out through the single mongos, so independent-region availability was
  not demonstrated. During the isolated interval the Karachi primary was ahead
  of its secondaries; they caught up after healing. Under CAP, majority
  consistency was favored over successful partitioned writes. BASE is visible
  in asynchronous secondary replication/eventual catch-up, not in a guarantee
  that every partitioned read succeeds. This reversible Docker network test is
  not a geographic partition; all sites share one physical host.
- **5.6 Failover:** Stopping Karachi's primary elected `karachi2` in 7,311 ms.
  A majority write succeeded on the new primary, and the former primary
  returned as a healthy secondary.
- **6.1 NoSQL:** The harness verified insert, update and delete on a temporary
  Booking_Activity document. It ran three real aggregations: regional activity
  counts (151.399 ms), payment kind/status and amount totals (92.967 ms), and
  published high-rating review tags and average ratings (16.075 ms).

The baseline and final counts were SQL Server 501,184 and MongoDB 320,000
(821,184 total); all matched, temporary records were removed, all 11 project
containers and replica sets were healthy, and measured container memory at the
end was 4.409 GiB. These are observed lab values, not capacity guarantees.

## Reproduction

From the repository root, with Phase 2 services running and the private `.env`
configured:

```bash
python -m distributed_testing.phase8
python -m pytest -q tests/test_health.py tests/test_phase7_evidence.py
git diff --check
```

The live runner deliberately stops/restarts project replica members and
temporarily moves the Karachi members to an isolated Docker bridge. It must not
be run while another team member is conducting cluster experiments. It never
removes volumes or modifies the original application records.
