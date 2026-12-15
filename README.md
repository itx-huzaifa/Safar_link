# SafarLink Express

Distributed Intercity Bus Ticket Booking System for a university Advanced
Databases project. Original repository name: `Safar_link`.

## Objectives

- Use SQL Server for relational data and ACID-critical booking operations.
- Use MongoDB for booking activity, payment events, and passenger reviews across
  the logical regions Lahore, Islamabad, and Karachi.
- Study transactions, query optimization, and distributed failure scenarios.
- Generate repeatable datasets with Faker and evaluate load with Locust.
- Present database dashboards with Chart.js.

Phase 1 provides the project scaffold and FastAPI health endpoint. Phase 2 adds
database infrastructure configuration, initialization, and verification tools.
The approved eleven-service cluster has been initialized and verified; live
results are saved in `evidence/phase2_cluster.json`. Startup remains resource-gated.
Phase 3 implements nine normalized SQL tables and three validated, regionally
sharded MongoDB collections. Phase 4 adds the group-seeded synthetic dataset,
safe batch loading and full-dataset verification. Phase 5 adds five analytics
queries, two views, two transactional procedures, a refund function and two
business-rule triggers. Business APIs and frontend pages remain deferred.
Phase 6 is finalized with measured query/index/statistics experiments, actual XML
plans and numbered coverage for 3.2–3.6. Using the documented 2,000 trip searches
to 150 hold attempts/sec, the optional report/history indexes are not retained
on the live peak path. All eighteen correctness indexes remain. The hash
comparison uses a documented configuration-based partitioning alternative.
Phase 7 implements and verifies ACID, schedules, concurrency, deadlock and
isolated recovery experiments. Phase 8 verifies SQL fragmentation, MongoDB
regional shard placement, replication, distributed queries/transactions,
controlled failures and failover; see `docs/phase8.md` and the actual outputs
under `evidence/phase8/`.
Phase 9 adds passenger and admin APIs. SQL Server remains authoritative for
booking/seat/payment state; a transactional SQL outbox delivers booking
activities and payment events idempotently to MongoDB and supports admin retry.
The successful isolated live booking evidence is in `evidence/phase9/`.
Phase 10 serves a responsive Bootstrap passenger portal, admin dashboard and
recorded database-lab view from FastAPI. Its live charts and tables use the
Phase 9 APIs; lab values are explicitly labeled as saved historical measurements.

## Technology stack

| Area | Technology | Current status |
| --- | --- | --- |
| Backend | Python, FastAPI, Uvicorn | Health endpoint implemented |
| Frontend | HTML, CSS, JavaScript, Bootstrap, Chart.js | FastAPI-served passenger, admin and lab pages |
| Relational database | SQL Server 2022 Developer | Nine normalized tables, analytics and transactional programming objects |
| Distributed data | MongoDB 8.0 | Three replicated shards; Lahore also stores cluster metadata |
| Infrastructure | Docker Compose | Resource-gated startup and verification scripts |
| Data generation | Faker with required group-number seed | Generator, batch loader and live verifier |
| Load testing | Locust | Directory reserved |
| Visualization | Chart.js | Deferred |
| Automated tests | pytest, HTTPX2 / FastAPI TestClient | Offline unit tests and opt-in live schema tests |

`requirements.txt` pins the API, test, database-driver, and environment-loader
dependencies needed for the implemented phases, including pinned Faker. Locust
remains deferred.

## Repository structure

```text
backend/app/           FastAPI application
scripts/               Private environment setup, startup, and verification
frontend/              Future frontend assets and pages
sqlserver/             Schema, programming objects and five analytics queries
mongodb/               Topology, validators, and administrative scripts
data_generation/       Deterministic generation, safe loading and dataset verification
query_optimization/    Repeatable benchmarks, actual-plan capture and isolated index experiments
transactions/          Future transaction and concurrency demonstrations
distributed_testing/   Replication, distributed-query, partition and failover experiments
load_testing/          Future Locust scenarios
tests/                 Automated application tests
evidence/              Actual validation output and implementation evidence
docs/                  Design notes and team explanations
```

Empty directories contain `.gitkeep` files so Git can retain the scaffold.
Generated datasets should go under `data_generation/output/`, which is ignored.
Keep deliberately selected, non-sensitive evidence under `evidence/`.

## Local setup

Run commands from the repository root. The API alone needs Python and pip;
database infrastructure additionally needs an x86_64 Linux Docker daemon and
Docker Compose supporting `start_interval` and `up --wait` (2.24 or newer).
The recorded Python environment is 3.14.4. Docker is unnecessary for `/health`.

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m scripts.prepare_env
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m scripts.prepare_env
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

The setup helper creates a private `.env` with random credentials and a shared
MongoDB internal-authentication key. It preserves an existing `.env`; privately
compare older files with `.env.example` before startup. Never print or commit
local credentials. `/health` remains independent of environment and databases.

- Health check: <http://127.0.0.1:8000/health>
- Interactive API documentation: <http://127.0.0.1:8000/docs>

`GET /health` returns HTTP 200 with `{"status":"ok"}`. It confirms the API can
respond; it does not check database availability.

### Backend API

Apply database programming objects and the non-destructive event outbox once:

```bash
python -m scripts.initialize_programming
python -m scripts.verify_api
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

`prepare_env.py` generates private passenger/admin bearer tokens and a demo
passenger identity when missing; it preserves existing `.env` values. See
`docs/phase9.md` for the short API and outbox explanation. The
passenger token operates as the configured demo passenger. The admin token
protects management, analytics, cluster-health and outbox-retry endpoints.
These are demonstration credentials and role checks, not production identity
management. Booking activities and payment events are committed to
`dbo.ApiEventOutbox` in the same SQL transaction as the business operation;
delivery uses deterministic MongoDB document IDs and admin retry at
`POST /api/admin/mongodb/outbox/retry`.

The Phase 10 UI is served at <http://127.0.0.1:8000/>. Passenger and admin
tokens are entered in the Demo access panel; the browser keeps the token only
for its current tab. The admin dashboard reads current revenue/occupancy from
SQL views, current MongoDB counts and outbox status. The Database lab page
reads saved Phase 4–8 experiment artifacts and labels them as recorded values.
See `evidence/phase10/` for the headless browser smoke output.

Passenger: `GET /api/passenger/trips/search`, `GET
/api/passenger/trips/{trip_id}/seats`, `POST /api/passenger/bookings/hold`,
`POST /api/passenger/bookings/confirm`, `GET /api/passenger/bookings`,
`POST /api/passenger/bookings/{booking_id}/cancel`, and `POST
/api/passenger/reviews`. Admin: paginated GET and status PATCH for
`/api/admin/buses`, `/routes`, and `/trips`; paginated passengers/bookings;
`GET /api/admin/analytics` and `GET /api/admin/mongodb/health`.

## Database infrastructure

Read `docs/phase2.md` before startup. The approved development topology uses
MongoDB 8.0's supported config-shard feature to share Lahore's replica members
between regional data and cluster metadata. Startup checks current Docker
capacity, host resources, free disk, and ports before making changes. The
configured container memory ceilings total 7.375 GiB; this is a planning budget,
not a measured minimum. Actual results belong in `evidence/`.

| Component | Count | Purpose |
| --- | ---: | --- |
| Lahore/config-shard members | 3 | `lahore_rs`: regional data and cluster metadata; shard ID `config` |
| Islamabad shard members | 3 | `islamabad_rs`: one primary and two secondaries |
| Karachi shard members | 3 | `karachi_rs`: one primary and two secondaries |
| mongos | 1 | Client query router |
| SQL Server | 1 | Relational engine, persistent system databases |

There are **11 services**, **three shards**, and **three replica sets**, each
with one primary and two secondaries. All three regions are logical regions
running on one physical host. **SQL Server and mongos remain single points of
failure**, along with that host. Infrastructure bootstrap reserves regional zone
ranges; Phase 3's separate initializer creates and shards the application
collections. Lowercase Phase 2 reservations remain as unused historical metadata.

```bash
python -m scripts.start_infrastructure --check-only
# Continue only after the capacity check succeeds:
python -m scripts.start_infrastructure
python -m scripts.verify_infrastructure --output evidence/current_infrastructure.json
python -m pytest -q tests
```

Startup pulls pinned images, starts the engines, initializes three replica
sets, creates administrative users, starts mongos, runs the official
`transitionFromDedicatedConfigServer` command, and registers the remaining two
shards and regional zones. Application records will use `safarlink`, separate
from MongoDB's internal `config` database.
It preserves named volumes and can be rerun with the same credentials.
Read-only verification checks both Python connections, all nine replica
members, shard registration, zones, health, and an idle replication-lag snapshot.
It records individual container memory usage and its total. Ten named volumes
retain SQL Server and all nine MongoDB members; no existing volumes are deleted.

SQL Server binds to `127.0.0.1:1433`; mongos binds to `127.0.0.1:27027` because
`27017` was already occupied. Change the corresponding port in `.env` if needed.
Internal MongoDB members have no published host ports. SQL Server uses the
Developer edition for non-production work; startup accepts its container EULA.

`backend/app/database.py` exposes `sqlserver_connection()` and `mongo_client()`.
They load `.env` only when called. SQL Server initially connects to `master`;
MongoDB clients connect through mongos. These administrative lab connections
are administrative lab connections; dedicated application accounts and business
APIs remain deferred. Schema tools explicitly select `SQLSERVER_APP_DATABASE`
(default `safarlink`) while infrastructure checks use `master`.

To stop this project while retaining its data:

```bash
docker compose stop
```

Do not remove volumes or prune unrelated Docker resources.

## Database schema and live verification

```bash
python -m scripts.initialize_schema
python -m scripts.verify_schema --output evidence/phase3_verification.json
```

Initialization creates missing SQL objects without dropping rows and creates
strict MongoDB validators with the unique shard key `{region: 1, _id: 1}`.
The live verifier automatically enables integration tests, saves JUnit results
to `evidence/phase3_tests.xml`, records actual catalogs and validators, and checks
that temporary fixture counts return to their original values.

SQL entities are Passenger, Bus, Terminal, Route, Route_Segment, Trip, Trip_Seat,
Booking, and Payment. Booking is one passenger/seat/whole-trip allocation.
Composite FKs and a filtered unique active-seat index prevent invalid references
and double booking. Seat state is derived; holds require explicit expiry release.
Payments represent charge/refund operations with DECIMAL amounts and unique
provider/event keys. SQL remains authoritative for allocations and money.

MongoDB collections are Booking_Activity, Payment_Event, and Passenger_Review.
All three physically allocate valid regional keys to Lahore's config shard,
Islamabad, or Karachi. SQL fragmentation is conceptual; all nine tables remain
on the single SQL Server instance.

Actual Phase 3 verification: **81 tests passed in 6.21 seconds**, including
all nine regional routing combinations. All temporary records were cleaned up.
The 11 infrastructure services remain healthy.

See [Phase 3 design and ER diagram](docs/phase3.md),
[fragmentation proofs](docs/fragmentation.md), and
[illustrative MongoDB documents](docs/mongodb_examples.json).

## Dataset generation and loading (Phase 4)

The team supplied **group number 3**. It is a required CLI argument, with no
default. Faker 40.69.0 and fixed historical dates make the artifacts reproducible.
The target is **821,184 records** across the nine SQL tables and three MongoDB
collections. See [Phase 4 design, counts and viva notes](docs/phase4.md).

```bash
python -m scripts.initialize_schema
python -m data_generation.generate --group-number 3
python -m data_generation.load --evidence evidence/current_load.json
python -m data_generation.verify --output evidence/current_dataset.json
SAFARLINK_INTEGRATION=1 python -m pytest -q --junitxml=evidence/current_tests.xml
python -m data_generation.measure --output evidence/current_resources.json
git diff --check
```

Run generation once into `data_generation/output/`; it refuses to overwrite an
existing directory. For a second deterministic generation, use a fresh
`--output data_generation/output/recheck`. To resume or verify existing data,
reuse the original artifacts with `load` and `verify` (optional `--input PATH`).
The loader refuses unowned nonempty target tables/collections. It checks hashes,
commits SQL tables with constraints enabled, and inserts Mongo documents with
majority writes. Identical reruns verify existing content and fill missing
observations without deleting or replacing rows. Do not run writers or live
schema tests concurrently with loading.

The top 500 of 50,000 passengers generate 40% of bookings and booking activities.
Late observations and duplicate gateway deliveries remain valid archive records;
SQL payments retain unique authoritative event IDs. SQL remains authoritative
for bookings, seats and financial operations. Every review references a completed,
confirmed SQL journey. All passenger information is synthetic.

Actual timings, counts, irregularity/skew measurements, physical placement and
resource consumption are saved under `evidence/phase4_*.json`. The measured run
and thirty-minute reproduction assessment are summarized in
`evidence/phase4_summary.json`; cold image pulls and clean-volume initialization
must be distinguished from an already-running cluster.

Verified seed-3 results: **821,184 records**, **63 dataset checks passed**, and
**96 tests passed in 8.06 seconds**. Generation took 14.07 seconds and the first
full load took 317.88 seconds, including parsing, hashing and constraint checks.
Both booking and activity skew measured 40.0%; 70,000 distinct late/duplicate
observations represent 8.52% of the entire dataset. An identical rerun inserted
zero new documents and verified every SQL row. All eleven containers stayed
healthy, with no restarts or OOM kills. The final memory snapshot was 4.74 GiB;
all ten persistent volumes occupied 2.69 GiB, including replicas and engine files.
Separately measured warm stages total 6.48 minutes. A cold clean-volume run
including dependency/image downloads has not been timed or certified under
thirty minutes.

## Relational database programming (Phase 5)

The nine normalized tables now have two reporting views, transactional seat hold
and idempotent simulated confirmation procedures, a refundable-balance function
and two set-based business-rule triggers. Five parameterized SQL queries cover
CASE, complex joins, correlated/non-correlated subqueries and revenue/occupancy
analytics. See [Phase 5 explanation and viva preparation](docs/phase5.md).

```bash
python -m scripts.initialize_programming
SAFARLINK_INTEGRATION=1 python -m pytest -q --tb=short -o junit_family=xunit1 --junitxml=evidence/current_programming_tests.xml
python -m scripts.verify_programming --tests-xml evidence/current_programming_tests.xml --output evidence/current_programming.json
python -m scripts.run_relational_queries --output evidence/current_queries.json
git diff --check
```

For a new environment, complete Phase 4 loading **before** installing Phase 5:
historical final-state bookings are imported before the new-entry trigger is
enabled. CREATE OR ALTER installation is repeatable and does not update existing
business rows. The verifier checks all seed-data hashes/references after tests
clean up their isolated records. No new indexes were added.

The refund rule returns the remaining successful charges for a booking cancelled
before departure; otherwise zero (NULL for an unknown booking). Confirmation
records a SQL-simulated charge and confirms the booking atomically. It does not
call a real payment gateway or publish MongoDB events. Direct concurrent payment
DML can receive a deadlock-victim error; rollback and unchanged-request retry
preserve the refund cap. Formal deadlock/recovery experiments remain Phase 7.

Actual results, installed definitions, query outputs, successful/rejected case
observations and dataset preservation are captured in
`evidence/phase5_verification.json`, its `_dataset.json` companion, and
`evidence/phase5_tests_final.xml`. Historical failed test runs are retained and
explained in the phase documentation.

Final Phase 5 results: **148 tests passed in 32.73 seconds** (the original 96 plus
52 new cases). All 63 dataset-preservation checks passed for **821,184 records**.
The views report **45.00% confirmed occupancy**, PKR **525,087,900** successful
charges, PKR **30,129,300** refunds and PKR **494,958,600** net paid. Route,
cash-flow and regional totals reconcile. All eleven containers remain healthy.
See `evidence/phase5_summary.json` and `evidence/phase5_queries_final.json`.

## Query processing and optimization (Phase 6)

Five workload queries were measured in baseline, non-index rewrite, index-only
and combined forms, with seven executions per variant and genuine actual XML
plans. All outputs matched. Combined median wall improvements ranged from
28.14% to 84.14%; the evidence also preserves regressions, including Q1's rewrite
alone and Q2's index-only variant. These are shared-host warm measurements,
including client transfer/fingerprinting, with separate server IO/CPU/time data.

```bash
python -m query_optimization.workload --repeats 7 --output evidence/current_phase6/workload
python -m query_optimization.ablation --repeats 7 --output evidence/current_phase6/ablation
python -m query_optimization.experiments --repeats 7 --output evidence/current_phase6/experiments
python -m query_optimization.experiments --write-plans-only --output evidence/current_phase6/experiments
python -m query_optimization.decision --profile query_optimization/case_profile.json --measurements evidence/current_phase6/experiments/write_tradeoff/write_tradeoff.json --output evidence/current_phase6/index_decision.json
python -m query_optimization.report --workload-dir evidence/current_phase6/workload --experiments-dir evidence/current_phase6/experiments --ablation-dir evidence/current_phase6/ablation --decision-file evidence/current_phase6/index_decision.json --output evidence/current_phase6/summary.json
SAFARLINK_INTEGRATION=1 python -m pytest -q -o junit_family=xunit1 --junitxml=evidence/current_phase6/tests.xml
python -m scripts.verify_programming --tests-xml evidence/current_phase6/tests.xml --output evidence/current_phase6/preservation.json
git diff --check
```

The experiments demonstrate stale statistics, genuine hash partitioning versus
B+ tree lookup and substantial covering-index write overhead on owned temporary
copies. No original rows, correctness indexes, volumes or global caches are
removed. No extra database or memory-optimized filegroup is introduced. The
suite passed **157 tests** and all **63 original dataset checks**, retaining
**821,184 records**. Finalization reused that evidence without repeating the
experiments/full suite. The 13.33:1 ratio applies only to trip searches and hold
attempts, not history requests and status updates. The wide history index is
excluded from the live peak deployment: its read gain has no specified demand
there, while measured update overhead is 341.07%. The update-only sensitivity
break-even is 0.217 history reads/sec at a hypothetical 150 status updates/sec;
actual INSERT cost is unmeasured. Every candidate's decision is in
`query_optimization/retained_indexes.json`.

See [Phase 6 measurements and reproduction](docs/phase6.md),
[relational algebra and optimizer analysis](docs/phase6_optimizer.md),
[B+ tree/hash/write trade-offs](docs/phase6_indexes.md), and
[final numbered coverage and hash-comparison qualification](docs/phase6_coverage.md).
Actual results are under `evidence/phase6_workload/`,
`evidence/phase6_experiments/` and `evidence/phase6_summary.json`.

## Tests and team verification

With the virtual environment activated, run:

```bash
python -m pytest -q tests
python -m pip check
# Explicit live test invocation (Linux/macOS):
SAFARLINK_INTEGRATION=1 python -m pytest -q tests
```

The health test uses FastAPI's in-process TestClient and checks both the HTTP
status and response body. Other unit tests check credential validation, cleanup,
and preservation of generated secrets. Unit tests need no running databases;
integration tests skip unless explicitly enabled. Live tests use only temporary
synthetic records and verify all nine collection/region routing combinations.
See the phase documentation for explanations and viva preparation. Real routing
plans are inspected to verify shard selection; Phase 11 adds measured local
load results, summarized below.

## Phase 7 — Transactions, Concurrency and Recovery

Phase 7 uses disposable SQL Server databases built from the existing schema and
transaction objects. Its ACID, schedule, anomaly, seat-contention, deadlock and
full-plus-log restore results are saved in `evidence/phase7/`; the application
dataset is counted before and after and remains at 821,184 records. The recovery
exercise restores to an isolated database rather than replacing `safarlink`.
Restore took 0.940 seconds; the measured backup-to-simulated-failure window was
0.018 seconds, against documented lab objectives of RPO 5 minutes and RTO 15
minutes. The restore models crash recovery without terminating the
shared SQL Server container. Seat-contention times are local fixture results,
not a throughput prediction.

```bash
python -m transactions.phase7
python -m pytest -q tests/test_phase7_evidence.py
```

See [Phase 7 experiment notes and viva explanations](docs/phase7.md),
`transactions/phase7.py` for the reproducible harness, and
`evidence/phase7/phase7_results.json` for the captured outputs.

Framework references: [FastAPI first steps](https://fastapi.tiangolo.com/tutorial/first-steps/)
and [FastAPI testing](https://fastapi.tiangolo.com/tutorial/testing/).

## Phase 11 — Integration and load testing

The private SQL Server password setting was restored from the existing
container configuration, without regenerating or displaying the credential.
The live end-to-end passenger/admin flow passed, including booking, payment,
cancellation/refund, review, analytics, and MongoDB synchronization. Temporary
records were removed and the original **821,184** records remained intact.

The Locust workload preserves the proposed 40:3 search/hold ratio but uses a
local 5-user baseline and 15-user 3x run. The latter achieved **15.22 requests/s**,
**100% valid service responses**, **78.17 ms mean latency**, and **110 ms P95**.
This is about **0.233%** of the corresponding 3x proposal target, not a test of
the proposed 2,000 searches/s and 150 hold attempts/s. Expected seat contention
responses (HTTP 409) are counted as valid responses. See
[Phase 11 results and reproduction](docs/phase11.md) and `evidence/phase11/` for
actual measurements, Locust CSVs, resource samples and reused Phase 8 failure
evidence. The first observed latency pressure was SQL-backed trip search; no
host or container saturation was measured. All eleven project containers
remained healthy after the tests.

## Upcoming passenger demo trips

The historical benchmark trips are retained. Twelve scheduled departures with
40 seats each were added for **2026-12-16 through 2026-12-22** using existing
routes, buses, terminals and seat manifests. The repeatable seed script inserts
only missing route/departure keys. Passenger search, seat hold, simulated
payment, cancellation/refund, and MongoDB event synchronization were verified
against one trip; its temporary booking was removed. See
[exact UI search combinations and reproduction](docs/demo_trips.md) and
`evidence/phase11/demo_trips.json` plus
`evidence/phase11/demo_booking_verification.json`.
