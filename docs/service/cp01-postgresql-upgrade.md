# v0.6.0 CP0.1: development database upgraded to PostgreSQL 16.16

- Date: 2026-12-11. Branch: `feature/v0.6.0-service-management`.
- **Verdict: GO for CP1 review.** CP1 is not started and not authorized.
- Scope: the native development database server only. Application code, dependencies, schema, Compose and CI (PostgreSQL
  17) are unchanged. Machine paths, exact commands and logs are in a private report outside Git.

## Result

The development application now runs on PostgreSQL 16.16 instead of 14.25, which reached end of life on 2026-11-12.
The data was moved by dump and restore into a new cluster. Every compared item was identical before and after. The old
server is stopped, unmodified and ready for a rollback.

Reasons for the verdict:

- all existing tests pass on 16.16, including the browser test that timed out in the previous full run;
- the live application, the real local model and all six demo roles work after the switch;
- a backup taken from 16.16 was restored into another new cluster and matched;
- the way back to 14.25 was rehearsed on a copy.

## Versions and build

| | Before | After |
|---|---|---|
| Server and client tools | 14.25 | 16.16 |
| Encoding, locale, time zone | UTF8, C.UTF-8, UTC | same |
| Extensions in the database | `plpgsql` | `plpgsql` |
| Network | loopback, port 5432, SCRAM-SHA-256 | same |
| Data checksums | on | on |
| Application role | not superuser, may create databases (for tests) | same |

- Source: `https://ftp.postgresql.org/pub/source/v16.16/postgresql-16.16.tar.bz2`. SHA-256
  `9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a`, equal to the official checksum file.
- Built in user space with gcc 11.4.0, `--without-readline --without-icu`, into its own prefix. Time zone data is the
  bundled copy. Nothing was installed on the system and no new build dependency was needed.
- PostgreSQL's own regression tests passed: 224 of 224, and the contrib tests.
- The build has no OpenSSL, so it has no TLS and no `pgcrypto`. The application uses neither here: connections stay on
  loopback.

## How the data was moved

1. A fresh backup of 14.25 was restored into a rehearsal cluster on another port. All tests below ran against it.
2. API and ingestion worker were stopped. A final 14.25 backup and a dump by the 16.16 client were taken.
3. That dump was restored into the final, new cluster on another port and compared with 14.25.
4. 14.25 was shut down cleanly, 16.16 took over port 5432, and API and worker were started again.

`pg_upgrade` was not used. Steps 2 to 4 took under a minute. The API was also stopped for about six minutes during the
browser tests, because they need its port.

### Comparison of 14.25 and 16.16

| Compared | Result |
|---|---|
| Digest of all rows in every table, sequences, columns, constraints, indexes, triggers, functions, owners, grants on tables and sequences, roles | 747 lines, identical |
| API reads: 140 routes for each of the six demo accounts and one anonymous caller | 980 responses, identical in status and content |
| Migrations | 41 applied, none pending, `makemigrations --check` clean |
| `verify_inventory` | consistent: 11 materials, 15 ledger rows |
| Stored IFC files | hashes unchanged, `storage_check` reports 0 problems |

Nothing was excluded: writers were stopped, so sessions and audit rows were compared too. Of the 980 reads, 592 return
data; the others are refusals and errors, which must also stay the same.

## Tests

All runs are new, made on 2026-12-11 against 16.16. Application code is that of v0.5.0 (`677768f`).

| Check | Result | Duration | Database | AI |
|---|---|---|---|---|
| Backend `pytest`, release selection | **1346 passed, 12 deselected** | 112 s | pytest's own, rehearsal cluster | no real model |
| Browser E2E, full normal suite | **45 passed, 1 skipped** | 369 s | `bim_platform_e2e`, rehearsal cluster, throwaway storage | scripted provider |
| Viewer unit tests | 57 passed | 0.5 s | none | none |
| Viewer typecheck; ruff; Django `check --deploy` | clean (one check silenced by project settings) | | | |
| Ingestion, storage and worker tests, final cluster | 33 passed | 7 s | pytest's own | none |
| Browser smoke test, six accounts | 36 of 36 | 22 s | live demo | none |
| **Real Qwen3.5-9B** through the browser | 2 questions answered, 1 proposal prepared and rejected | 2.0 to 6.3 s each | live demo | **real, local** |

- The skipped test is the generator for documentation screenshots. It runs only on request.
- `assistant.spec.ts:89` timed out on 2026-12-10 on a slower machine. Here it passed in the normal suite in 20.9 s, so the
  trace-off diagnostic was not needed.
- Upload and ingestion were tested only in isolated databases, not in the demo project.
- The real-model run is a smoke test, not a quality measurement. No frozen benchmark was rerun, and all tracked files
  under `bench/` and `docs/` had unchanged hashes after the test runs.
- The live smoke tests left only sign-in data and assistant records: 6 more sessions, last-login times, 3 assistant runs and
  1 rejected proposal. Tasks, materials and the other project data did not change.

## Backup and rollback

- **Before:** a backup was taken for the rehearsal and another after the writers stopped. Older backups are kept.
- **After:** a 16.16 backup (database and stored files, with checksums) was restored with the procedure for a new
  machine into a separate cluster and separate storage. Digests, all 980 reads, migrations, file hashes and inventory
  matched the live system.
- **Rollback rehearsal:** a *copy* of the old cluster was started with the 14.25 programs on another port. It matched the
  state at the switch. The original cluster was hashed before and after and did not change.
- **No rollback was executed.** The rollback script is written and syntax-checked, but has never been run.

Rollback steps, scripted in the private recovery folder: stop API and worker, save a 16.16 backup, stop 16.16, start the old
cluster with its old scripts, start API and worker, then check version, migrations, inventory and storage. No application
setting has to change.

A rollback returns to the state at the switch. Later data would exist only in the 16.16 backup, and the 14.25 tools cannot
read that file (tested). It would have to be moved by hand.

## Differences and limits

- The `public` schema keeps its PostgreSQL 14 grants, under which every role may create objects in it. New PostgreSQL 16
  databases are stricter. The application role is the only non-administrator role, so this has no effect now.
- `postgres` may not sign in over the network, only through a private local socket.
- All backups are on one network disk. That is **not** off-site protection.
- The live cluster is on container-local disk. A new container needs a restore from the latest backup.
- Compose and CI were not run: nothing in them changed and nothing was pushed.

## Git

| Commit | Content |
|---|---|
| `4b82ba7` | coding-agent handover (on `main`) |
| `cb07d48` | CP0 review and [approved decisions](cp0-approved-decisions.md) (on `main`) |
| the commit that adds this file | this report, the project handover and one README line (feature branch) |

Nothing was pushed, merged or tagged. Tag `v0.5.0` and the remote `main` are still at `677768f`.

## State and next step

API, worker, viewer, PostgreSQL 16.16 and Qwen3.5-9B are running on the development machine. Open
`http://localhost:5174`; from another computer, forward that port first. The demo accounts and passwords are unchanged;
the private handover says where they are stored.

Recommended next: the owner reviews this report and, if satisfied, approves the scope of **CP1** (two service roles,
assets, work orders, requests, completion records, first interface). To resume, read `CLAUDE.md`, the
[project handover](../PROJECT_HANDOVER.md) and the private handover. Keep the old runtime, cluster and backups until the
owner accepts the upgrade; removing them is a separate decision.
