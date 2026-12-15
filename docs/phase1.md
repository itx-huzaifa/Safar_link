# Phase 1 implementation notes

The repository was inspected before editing: branch `architecture`, initial
commit `32736ca`, a short tracked `README.md`, and untracked PyCharm `.idea/`
files. The README was expanded and the PyCharm files were preserved locally.
No repository or ancestor `AGENTS.md` instructions were found.

## Why these files exist

- `backend/app/main.py` defines the FastAPI application and one health route.
  Its response is deliberately independent of databases so the scaffold can
  run before infrastructure is built. Package markers make imports explicit.
- `tests/test_health.py` verifies the observable API contract: status 200 and
  the expected JSON. TestClient exercises application routing in process.
- `requirements.txt` contains only the web framework, ASGI server, test runner,
  and HTTP client needed for this phase. Direct dependencies are pinned to the
  installed versions; the evidence records transitive versions as well. HTTPX2
  is used because the installed Starlette TestClient deprecates legacy HTTPX.
- `.gitignore` keeps environments, PyCharm settings, secrets, generated data,
  local database files, and temporary output out of version control. Curated
  evidence remains visible so the team can review it.
- `.env.example` documents safe placeholder names for later database settings.
  There is no settings loader yet because Phase 1 needs no configuration.
- The root README describes the intended system, current scope, directory
  responsibilities, and commands needed to reproduce the health test.
- Reserved directories separate later database, dataset, transaction, query,
  distributed-testing, load-testing, frontend, and evidence work without
  implementing those phases prematurely.

## Individual understanding and original evidence

Each teammate should run the setup and test commands, inspect the route and
test source, and explain how a request reaches the returned JSON. In a local
exercise, change the response value, observe the existing test fail, and
restore the original value. Explain why the test needs updating if the API
contract changes, and why a passing health check says nothing about ACID
correctness or replication.

Keep your own dated command output and notes in `evidence/` when performing
these exercises. Label the environment, command, and observed outcome. Never
include credentials or claim that assistant-generated scaffolding alone
proves individual authorship or understanding. Follow the university's
requirements for acknowledging assistance.

`evidence/phase1_validation.txt` records the actual checks performed during
initialization. No database cluster, dataset generation, booking logic,
frontend pages, query plans, or performance measurements are part of Phase 1.
