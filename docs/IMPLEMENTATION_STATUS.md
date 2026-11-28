# Implementation Status

**Current checkpoint: ALL STAGES (00-03) COMPLETE. Level 1 implemented; Docker and the Windows instructions are NOT verified.**

## Completed
- **Stage 00**: skeleton, FastAPI, pytest, Dockerfile/compose, docs, Windows setup guide.
- **Stage 01**: money/cart models, JSON rule schema + validation, all 7 promotion types, eligibility, unit usage + exclusivity, evaluator.
- **Stage 02**: exact optimizer (exhaustive DFS + duplicate elimination, evaluation cap), deterministic tie-break, explanation trace, exact order-discount allocation, 40 hand-computed golden carts (9 greedy-failure carts proven against two naive greedy pricers), determinism test, harness scripts.
- **Stage 03**: `POST /quote` with readable 422 errors, examples in `docs/examples/`, API tests (incl. all 40 golden carts over HTTP), README, `docs/DESIGN.md` (+ `DESIGN.pdf`, 2 pages).

## Test results (Linux, Python 3.12.3)
- `python -m pytest -q` -> **458 passed, 0 failed** (1 harmless Starlette/httpx deprecation warning).
- `python -m harness.check_determinism` -> DETERMINISM OK (G21, G35, G40 x 1,000 runs).
- `python -m harness.check_sums` -> checked 540 quotes, SUMS OK.
- Live uvicorn + curl smoke test: `/health` 200, `/quote` (PDF example) total 3400, invalid body 422.

## NOT verified (must be done by the owner)
- **`docker compose up --build` was never executed** (no Docker in the build environment). Only the container contents were reproduced in a clean virtualenv (runtime requirements + `app/`): health 200, quote 3400, healthcheck command 200.
- **Windows PowerShell / winget instructions were not executed on Windows.**
- Design doc page count (2) was measured by rendering a compact PDF with LibreOffice; the Markdown has no page notion.

## Known limitations
See README ("Known limitations") and `docs/DESIGN.md` section 7: no Level 2/3 (versioning, replay, persisted redemption limits, p95 load test, simulation, property-based tests); exponential worst-case search bounded by `max_evaluations` (`optimal:false` when hit); caller-supplied visit/redemption data is trusted; no partial-quantity refunds.

## Before submitting
1. Run `docker compose up --build` on Windows and open http://localhost:8000/docs; run the PowerShell quote command from the README.
2. Commit and push (owner handles Git).
3. Rename the final ZIP to `FullName_P3.zip` (the zip contains one project folder `P3_promotion_engine`) and email it to hr.india@aptos.com before **28 Nov 2026, 11:00 PM IST**.
