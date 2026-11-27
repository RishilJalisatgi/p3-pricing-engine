# Implementation Status

**Current checkpoint: Stage 00 complete (awaiting approval for Stage 01).**

## Completed (Stage 00)
- Requirements, guidelines, status, setup docs and README (Windows PowerShell instructions).
- FastAPI app with `GET /health`, Swagger UI at `/docs`.
- pytest setup; 5 smoke tests.
- Dockerfile, `docker-compose.yml`, `.dockerignore`, `.gitignore`.
- Empty `app/engine/` and `harness/` packages.

## Test results (Stage 00)
`python -m pytest -q` -> 5 passed (Linux, Python 3.12.3). Also confirmed with a live `uvicorn` run: `/health` returned 200 JSON and `/docs` returned 200.

## NOT verified
- **Docker / Docker Compose: NOT tested.** Docker was unavailable in the build environment. Dockerfile and compose file are written but unexecuted. Please run `docker compose up --build` yourself.
- PowerShell instructions were written from knowledge of Windows tooling, **not executed on Windows**.

## Pending
- Stage 01: money/cart models, rule schemas + validation, all 7 promotion types, per-type unit tests.
- Stage 02: optimizer, tie-break, trace, allocation, 40 golden carts (>= 8 greedy-failure).
- Stage 03: `POST /quote`, API tests, Docker verified, README completion, design doc, harness scripts, final `FullName_P3.zip`.

## Known limitations
- No pricing logic yet. No `POST /quote`.
- Harness folder is a placeholder.

## Git reminder
Commit and push now; then at least every 2 hours. Suggested: `chore: stage 00 foundation (FastAPI health, pytest, Docker, docs)`.

## Next checkpoint
Stage 01 (needs explicit approval).
