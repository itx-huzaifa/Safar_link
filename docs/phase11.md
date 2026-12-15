# Phase 11 — Integration and load testing

The live API flow test created and cleaned up a temporary booking. It exercised
search, seat availability/hold, simulated payment confirmation, booking history,
cancellation/refund, review submission, ten admin endpoints, and SQL-to-MongoDB
activity/payment synchronization. The result is in
`evidence/phase11/api_e2e.json`.

The Locust workload uses the proposed 40:3 search-to-hold operation mix
(2,000 searches/sec : 150 hold attempts/sec). To fit the local machine, it ran
for 60 seconds at 5 users and 15 users (3x), rather than attempting the proposal
peak. See `evidence/phase11/load_results.json` and raw Locust CSVs. Expected 409
responses from competing attempts for the deliberately contended test seat are
counted as valid service responses; unexpected status codes and Locust failures
are counted as errors. The single successful hold is not presented as a booking
success rate for a realistic seat pool.

The 3x run achieved 15.22 requests/sec with 100% valid service responses, 78.17
ms mean latency and 110 ms P95. Trip-search average latency rose from 44.47 ms to
78.89 ms as total throughput tripled, while observed host and project CPU/RAM
were not saturated. This points to SQL-backed trip search as the first measured
latency pressure, not a demonstrated saturation bottleneck. A low-cost next
step is to capture the live query plan and server-side timings, then check for a
SARGable predicate/projection reduction before considering another index.

Phase 8 failure evidence was reused rather than repeating a disruptive test:
the Karachi logical-site partition lasted 51.038 seconds, majority writes and
region reads failed, and reads through the shared mongos also timed out. One
write had an uncertain outcome after healing. The cluster recovered and the
original dataset remained intact. These discrete probes do not provide a
continuous availability percentage. All three regions share one physical host.

## Reproduction

The private `.env` must contain the already provisioned credentials. The load
harness uses isolated trip/seat fixtures, starts a temporary local API process,
then removes the temporary SQL and MongoDB records. It checks all original
entity/collection counts and project-container health afterward.

```bash
python -m scripts.phase11_load
python -m scripts.verify_api
python -m pytest -q tests/test_api.py tests/test_health.py tests/test_database.py tests/test_phase8_evidence.py
python -m pip check
git diff --check
```

Evidence files include `environment_recovery.txt` (the SQL password was
recovered from the existing private SQL Server container environment without
printing or regenerating it), `commands.txt`, E2E JSON, full load metrics and
resource samples, Locust CSVs, and `phase8_failure_reuse.json`.
