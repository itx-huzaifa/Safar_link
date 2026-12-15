# Phase 2: approved config-shard infrastructure

This document includes the dated Phase 2 snapshot before application schemas.
Phase 3 adds the schemas described in `phase3.md`; the current infrastructure
verifier now permits them and uses their canonical collection names. Historical
Phase 2 evidence remains unchanged.

## Architecture and university scope

The approved topology has eleven containers, three shards, and three replica
sets. Each regional set has three data-bearing, voting, electable members: one
primary and two secondaries. No arbiters or single-member regional shards are
used. All three regions are logical regions running on one physical host;
these containers do not establish geographic or host-level disaster recovery.
SQL Server and mongos each remain a single point of failure, as does the host.

| Services | Replica set | Registered shard ID | Responsibilities |
| --- | --- | --- | --- |
| `lahore1`, `lahore2`, `lahore3` | `lahore_rs` | `config` | Lahore data and cluster metadata |
| `islamabad1`, `islamabad2`, `islamabad3` | `islamabad_rs` | `islamabad_rs` | Islamabad data |
| `karachi1`, `karachi2`, `karachi3` | `karachi_rs` | `karachi_rs` | Karachi data |
| `mongos` | None | None | One query router |
| `sqlserver` | Separate SQL Server engine | None | One relational server |

```mermaid
flowchart TD
    Python[Python connection utilities] --> SQL[SQL Server: single instance]
    Python --> Router[mongos: single router]
    Router --> Lahore[lahore_rs: 3 members, Lahore data and config metadata]
    Router --> Islamabad[islamabad_rs: 3 data members]
    Router --> Karachi[karachi_rs: 3 data members]
```

Lahore's three mongod processes fulfill both config-server and shard roles.
They are counted once. Compared with the previous fourteen-container proposal,
this removes a separate three-member metadata replica set. It couples Lahore
and metadata resource usage and recovery, which is acceptable for this small
lab. Each set retains a majority after one member fails. Losing a majority
prevents normal writes; that is expected behavior in partition experiments.

## Official initialization and authentication

The images remain pinned to `mongo:8.0.16` and
`mcr.microsoft.com/mssql/server:2022-CU22-ubuntu-22.04` for Linux amd64.
The bootstrap sequence follows MongoDB's documented config-shard mechanism:

1. Check resources, configuration, and host ports, then pull the two images.
2. Start SQL Server and the nine mongod processes. Lahore uses `--configsvr`;
   the other two replica sets use `--shardsvr`.
3. Initiate each set once. Lahore's replica configuration has `configsvr: true`.
4. Create shard-local administrators on Islamabad and Karachi's current primaries.
5. Start mongos with `lahore_rs/lahore1:27017,lahore2:27017,lahore3:27017`.
6. Create the cluster administrator through mongos, using the localhost exception
   only before the first user exists.
7. Through mongos, run `db.adminCommand({transitionFromDedicatedConfigServer: 1})`.
   This officially registers Lahore under MongoDB's fixed shard ID `config`.
   The script checks first and skips the transition if it is already registered.
8. Add Islamabad and Karachi, then associate one shard with each regional zone.

Verification requires MongoDB feature compatibility version 8.0. Scripts do not
silently alter an existing FCV, reset passwords, rewrite replica identities, or
edit internal sharding metadata directly. Supported administrative commands are
used for registration and zones. Repeated startup uses the same credentials,
existing named volumes, current elected primaries, and existing registrations.

`prepare_env.py` preserves an existing private `.env`. Credentials and the
shared internal-authentication key come from that file or process environment.
The container wrapper creates a mode-0400 keyfile and drops to the image's
`mongodb` user. Passwords are never passed as command-line arguments or written
to evidence. Health checks use lightweight MongoDB TCP probes and SQL SELECT 1;
full authenticated connectivity and topology checks are performed separately.

Ten project-scoped named volumes persist SQL Server and all nine mongod nodes.
Existing Lahore, Islamabad, Karachi, and SQL volume names are retained. Removed
config-only service definitions do not delete any old volumes. No volume prune
or `down -v` is part of setup. Unused image volume paths are tmpfs; mongos has no
persistent data. Host ports publish only SQL Server at 127.0.0.1:1433 and mongos
at 127.0.0.1:27027. Other MongoDB members are private to the project bridge.
MongoDB uses keyfile/SCRAM authentication without TLS in this local lab. SQL
connections require encryption and the health check trusts its local certificate.

## Regional fragmentation without application schemas

Three zones map to three shards: Lahore to `config`, Islamabad to `islamabad_rs`,
and Karachi to `karachi_rs`. Nine zone ranges are reserved for future namespaces:

- `safarlink.booking_activity`
- `safarlink.payment_events`
- `safarlink.passenger_reviews`

Each zone range is `{region: <zone>, _id: MinKey}` inclusive to
`{region: <zone>, _id: MaxKey}` exclusive. These prepare a future compound shard
key `{region: 1, _id: 1}` using ordinary identifiers. Later schema work must
validate the three region values and exclude special boundary identifiers.
No application collections, indexes, tables, user databases, or datasets are
created here. Physical data/chunk allocation takes effect only after collection
sharding is explicitly implemented in a later phase. Zone metadata alone is
not evidence that documents have been distributed.

All shards use journaled WiredTiger, normal majority semantics, and no arbiters.
Python's MongoDB client connects through mongos with `w=majority`. Once collections
exist, this topology supports cross-shard queries and multi-shard transactions.
Those data-level operations are not executed in this schema-free phase. SQL
Server and MongoDB do not share an automatic cross-engine ACID transaction.

## Resource budget and measurement

| Component | Configured ceiling | Other settings |
| --- | ---: | --- |
| Nine mongod members | 9 x 512 MiB = 4.5 GiB | 0.25 GiB WiredTiger cache each; 128 MiB oplog target |
| SQL Server | 2.5 GiB | MSSQL_MEMORY_LIMIT_MB=2048 |
| mongos | 384 MiB | Lightweight TCP liveness probe |
| Total | 7.375 GiB | Container ceilings are limits, not preallocated memory |

Planning estimates are roughly 3.5–5 GiB idle RAM and 5–9 GiB initial disk usage
for images, database files, journals, oplogs, and logs. These are not measured
results or guarantees. The conservative startup gate budgets the full container
ceilings plus current unrelated-container usage and 1 GiB daemon/VM headroom.
It also checks four Docker CPUs and at least 12 GiB free workspace disk. Host
RAM availability is reported separately because Docker VM allocations and host
memory accounting differ. No Docker allocation or unrelated service is changed.
On remote Docker hosts, separately check physical disk and connection addresses.

The current pre-start snapshot is saved under
`evidence/phase2_config_shard_environment.json`. Historical Phase 2 environment
and validation records describe the earlier proposal and are retained as history.
The latest `phase2_status.json` and live verification output identify the current
state. Exact startup output is saved in `phase2_config_shard_startup.txt`.

The verifier records a dated `docker stats --no-stream` snapshot per project
container and sums reported memory usage. On Linux this excludes inactive file
cache; it is not process RSS or peak usage. The lag check connects directly to
each member and compares its own `lastAppliedWallTime` with a primary sampled
first. Negative offsets are clamped to zero. The samples are sequential, not
simultaneous, and can understate transient lag. It separately retains coarse
heartbeat-derived offsets, which may be several seconds stale. Neither metric
is a workload latency benchmark; idle zeros do not establish zero latency.
The initial heartbeat-only result is retained in `phase2_cluster_initial.json`.

## Running, verification, and individual understanding

From the repository root with the virtual environment active:

```bash
python -m scripts.prepare_env
docker compose config --quiet
python -m scripts.start_infrastructure --check-only
python -m scripts.start_infrastructure
python -m scripts.verify_infrastructure --output evidence/phase2_cluster.json
python -m pytest -q tests
python -m pip check
git diff --check
docker compose ps
```

Never capture expanded Compose configuration or Docker environment fields;
those contain credentials. Verification checks SQL Server SELECT 1 and version,
authenticated mongos connectivity, exactly three registered shards including
`config`, three replica sets with nine healthy members, FCV 8.0, majority
journaling, three regional zones, nine reserved ranges, eleven service health
states, absent application schemas, memory usage, and an idle lag snapshot.
It returns nonzero on failure and does not invent replacement success results.

No failure experiment is automatically run in this phase. Later controlled
experiments can stop a selected project member or disconnect it from the project
bridge, observe elections/lag/majority availability, and restore it. Determine
the current primary from actual status first. Never target unrelated containers.
Lahore failures affect both its regional data and metadata replica roles.

Each teammate should explain why `config` is one of the three shards, distinguish
replica members from shards and mongos, inspect actual zone bounds, and rerun
verification. Keep dated original output and acknowledge assistance according
to university rules. The Phase 1 health endpoint remains independent of databases.

## Observed verification on 2026-12-14

The saved live check at `2026-12-14T18:23:00.633655+00:00` passed. All eleven services
were running and healthy. SQL Server reported `16.0.4225.2`
and SELECT 1 succeeded; mongos reported MongoDB `8.0.16`.
Exactly three shards were registered, including Lahore's `config` shard. Three
replica sets each had one primary and two healthy secondaries, FCV 8.0, and
majority journaling enabled. Cluster default and client write concern both used
`majority`. Three zones and nine reserved ranges were verified. SQL application
databases and MongoDB application collections remained absent.

| Component group | Reported Docker memory snapshot |
| --- | ---: |
| Lahore/config shard | 551.5 MiB |
| Islamabad shard | 515.5 MiB |
| Karachi shard | 514.2 MiB |
| mongos | 29.1 MiB |
| SQL Server | 841.4 MiB |
| **Total** | **2.394 GiB** |

This is idle/startup verification consumption, not peak or load-test sizing.
The direct applied-time sample found all members zero seconds behind their
sampled primary reference. The initial heartbeat-only sample included offsets
up to ten seconds and is retained separately; it was not substituted for a
workload replication-latency measurement. Final runtime inspection recorded zero
restarts and no OOM kills. The startup rerun preserved all eleven container IDs
and skipped the already-completed config-shard transition.

Project data-volume filesystem allocation was approximately
1.907 GiB, excluding image layers. All
55 pre-existing volumes remained present, and all
7 previously running unrelated containers
remained running under their original IDs. Final tests: **4 passed in 0.25s**;
pip check and git diff --check passed. No failure/partition workload, data-level
cross-shard transaction, dataset generation, or performance benchmark was run.

References: [official config-shard startup](https://www.mongodb.com/docs/v8.0/tutorial/start-a-sharded-cluster-with-config-shard/),
[transition command](https://www.mongodb.com/docs/v8.0/reference/command/transitionFromDedicatedConfigServer/),
[zone reservations](https://www.mongodb.com/docs/v8.0/reference/method/sh.updatezonekeyrange/),
[transaction restrictions](https://www.mongodb.com/docs/v8.0/core/transactions/),
and [SQL Server containers](https://learn.microsoft.com/sql/linux/quickstart-install-connect-docker).
