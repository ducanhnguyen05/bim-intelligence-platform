# BIM Intelligence Platform: instructions for coding agents

Read [docs/PROJECT_HANDOVER.md](docs/PROJECT_HANDOVER.md) first: current state, decisions, next checkpoint.
Machine-specific details (paths, recovery scripts, backups, private test models) are in `PRIVATE_HANDOVER.md`,
outside Git, in the parent folder of `STORAGE_ROOT` (set in `backend/.env`). Read it before touching services or data.

## Structure
| Path | Contents |
|---|---|
| `backend/` | Django API, IFC ingestion worker, `projects`, `bim`, `tasks`, `logistics`, `assistant` (see `backend/README.md`) |
| `apps/viewer/` | TypeScript viewer and workspace (Vite, That Open Components), unit and e2e tests |
| `deploy/` | Docker Compose deployment; `deploy/ai/` starts the local model servers |
| `docs/` | ADRs (`docs/adr/`), limitations, release notes, AI reports (`docs/ai/`) |
| `bench/` | benchmarks and evaluation evidence |

The code and its migrations are the source of truth, then the ADRs, then the reports. PostgreSQL holds project data;
the uploaded IFC file is never modified.

## Commands
- Backend setup, run, tests and checks: `backend/README.md`. Viewer (in `apps/viewer/`): `npm run dev`,
  `npm run typecheck`, `npm test`, `npm run test:e2e`.
- Local AI settings and serving: `docs/ai/local-models.md`.
- Environment lost or new machine: follow the recovery procedure in the private handover. Never initialize over an
  existing database cluster, and never reseed or reset the development database without asking.

## Boundaries
- Permissions are enforced on the server, per project role. Workers see only their own tasks; supplier, reference and
  price data stay with the owner and Logistics.
- The assistant uses permission-checked tools only. It prepares proposals; a user confirms each one. Do not weaken this.
- AI is local only: no hosted provider, no paid API. Servers bind to loopback. Enable `ai_policy --mode local` only for
  the synthetic demo project unless the owner approves a private one.
- Never commit credentials, `.env` files, database dumps, IFC uploads, private models or their details, model weights,
  or screenshots of private models. Never print secrets.
- Frozen evaluation evidence (`bench/ai/`, `docs/ai/`, v0.5.0) is read-only. Scripts in `apps/viewer/tests/ai-demo/`
  can write into it and into `docs/screenshots/`: do not run them casually.
- Use isolated databases for write tests (`bim_platform_e2e`, pytest's own). Do not touch other projects on the machine.
- No system packages, dependency upgrades or model downloads without approval.

## Working method
- Work to the approved checkpoint, then stop and report. Do not start roadmap items without an approved scope.
- At each checkpoint update `docs/PROJECT_HANDOVER.md`, and the private handover if the environment changed. State
  separately what is implemented, what was tested (and how), and what is only proposed.
- Git: small, meaningful local commits under the configured identity. **No AI co-author trailers.** Ask before any
  push, merge or tag. Never discard existing changes.
