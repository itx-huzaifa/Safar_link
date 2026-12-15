# Phase 7 — Transactions, Concurrency and Recovery

All experiments ran in uniquely named disposable databases created from the
project's existing SQL schema and seven programming objects. The application's
`safarlink` database and all generated records were left unchanged. The seat
contention experiment used an actual synthetic `Trip_Seat` key in the isolated
database. No SQL Server container or shared service was killed.

## Results and viva notes

| Requirement | Demonstration and result |
|---|---|
| 4.1 ACID | Committed two values; rolled back a transaction after a CHECK violation (SQL error 547); and used `SAVE TRANSACTION`/`ROLLBACK TRANSACTION savepoint` to undo only the second write. The final values show both atomic rollback and the valid savepoint outcome. |
| 4.2 Schedules | Four transactions, each with three operations. The conflict graph for the first schedule is acyclic (`T1→T2`, `T1→T3`, `T2→T4`, `T3→T4`), so it is conflict-serializable in order T1,T2,T3,T4. The counter-schedule has `T1→T2` and `T2→T1`; it is not conflict-serializable or view-serializable. Its cross-reads are dirty, so it is nonrecoverable, not cascadeless and incompatible with strict 2PL. Strict 2PL permits the first schedule by holding write locks through commit. |
| 4.3 Concurrency | Two connections read the same value before writing; one increment was lost. `UPDLOCK,HOLDLOCK` serialized the increment and preserved both. `READ UNCOMMITTED` observed value 999 before rollback; `READ COMMITTED` blocked about 203 ms and saw the rolled-back value. A committed update changed a repeated read from 2 to 3; `REPEATABLE READ` kept it at 3 and blocked the writer (lock timeout 1222). A range count changed 2→3 under `READ COMMITTED`; `SERIALIZABLE` range locks rejected the concurrent insert with 1222 until the reader committed. |
| 4.3 seat cost | Three rounds of four concurrent read-then-update transactions on one real `Trip_Seat` row. Median wall time was 93.334 ms at `READ COMMITTED` (12/12 committed) and 3,416.876 ms at `SERIALIZABLE` (3/12 committed; 9 deadlock victims, error 1205). This is a small local contention demonstration, not a TPS forecast. |
| 4.4 Deadlock | Opposing row lock order produced a genuine SQL Server victim (1205). The wait-for cycle is T1 holding row 1 and waiting for row 2, while T2 holds row 2 and waits for row 1. The `system_health` Extended Events deadlock XML was saved. Acquiring rows in ascending primary-key order completed both transactions. Wait-die is a timestamp-policy simulation only. |
| 4.5 Recovery | An isolated FULL-recovery database recorded T1–T5 commits, a checkpoint and active uncommitted T6. A full backup and a log backup were restored to another isolated database. SQL Server recovery redid T1–T5, undid T6, and restored values `[15,22]`; T7, committed after the captured log, was absent. This restore is the crash-recovery demonstration; no shared server process was crashed. |

The stated recovery objectives for this exercise are RPO 5 minutes and RTO 15
minutes. The isolated restore completed in **0.940 seconds**. The simulated
failure marker followed the completed log backup by **0.018 seconds**, meeting
the stated RPO in this run; T7 was intentionally committed after the backup
and is absent from the restore. These are one-run lab observations, not a
production SLA. WAL means the
log record must be durable before its changed data page; violating WAL can leave
committed changes unavailable for redo or make interrupted changes impossible
to undo consistently.

## Evidence and reproduction

- `evidence/phase7/phase7_results.json` — ACID, schedules, anomaly results,
  deadlock output, backup/restore timing, and SQL+Mongo count preservation.
- `evidence/phase7/phase7_concurrency.json` — focused follow-up seat run with
  three timing rounds and exact SQL error details.
- `evidence/phase7/phase7_recovery.json` — final backup-to-crash RPO window
  and isolated restore timing.
- `evidence/phase7/deadlock_graph.xml` — captured SQL Server `system_health`
  deadlock report.
- `evidence/phase7/full_backup.bak`, `log_backup.trn` — actual synthetic lab
  backups used for restore verification; no credentials are included.

Run from the repository root after starting the existing infrastructure and
configuring the private `.env`:

```bash
python -m transactions.phase7
python -m pytest -q tests/test_phase7_evidence.py
git diff --check
```

`transactions.phase7` drops only its randomly named lab and restored databases.
The focused suite checks saved actual evidence and does not connect to databases
or rerun the lab.
