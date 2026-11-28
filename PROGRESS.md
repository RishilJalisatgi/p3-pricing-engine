# PROGRESS (Stage 02 in components)

Rule: no Git operations by the assistant; the owner commits/pushes.

| Component | Status | Tests |
|---|---|---|
| C1 Exact optimizer core | DONE | tests/test_optimizer.py: 72 passed |
| C2 Explanation trace | DONE | tests/test_trace.py: 10 passed |
| C3 Order-discount allocation + partial refund | DONE | tests/test_allocation.py: 109 passed |
| C4 Golden pack part 1 (carts 1-20) | DONE | tests/test_golden.py: 21 passed (20 carts + size check) |
| C5 Golden pack part 2 (carts 21-40, 9 greedy-failure) + 1000-run determinism + harness | DONE | test_golden.py (now 40 carts + greedy proofs), test_determinism.py |

Full suite after C5: **389 passed** (all of Stage 02 complete).

## Files changed
- C1: NEW `app/engine/optimizer.py`, `tests/test_optimizer.py`
- C4: NEW `tests/golden/golden_01_20.json`, `tests/test_golden.py` (loads every `tests/golden/golden_*.json`; `EXPECTED_PACK_SIZE` is 20 now -> set to 40 in C5)
- C3: NEW `app/engine/allocation.py`, `app/engine/quote.py` (`price_cart`), `tests/test_allocation.py`
- C2: NEW `app/engine/trace.py`, `tests/test_trace.py`; `optimizer.py` gained optional `require` arg; guidelines/status/PROGRESS/HANDOFF updated

## Stage 02 COMPLETE
Golden pack = 40 hand-computed carts (G01-G40), 9 greedy-failure carts (G21-G29) verified against two naive greedy implementations in `tests/greedy.py`; tie-break carts G30-G33; harness scripts `harness/check_determinism.py`, `harness/check_sums.py`.

## Files changed in C5
NEW `tests/golden/golden_21_40.json`, `tests/greedy.py`, `tests/test_determinism.py`, `harness/_common.py`, `harness/check_determinism.py`, `harness/check_sums.py`; UPDATED `tests/test_golden.py`, `harness/README.md`, docs.

## Stage 03 components
| Component | Status | Tests |
|---|---|---|
| S3-A API: `POST /quote`, 422 handler, schemas, examples, API tests | DONE | tests/test_api.py: 69 passed (incl. all 40 golden carts over HTTP) |
| S3-B Docker verification + README completion | DONE (Docker itself NOT runnable here -> untested; container contents simulated) | suite 458 passed |
| S3-C docs/DESIGN.md (2 pages) + inspection + final zip | DONE | suite 458 passed, harness OK |

Full suite after S3-A: **458 passed**.
Files changed in S3-A: NEW `app/schemas.py`, `tests/test_api.py`, `docs/examples/0{1..4}_*.{request,response}.json`; UPDATED `app/main.py` (POST /quote, error handlers), `app/engine/models.py` (`Line.qty` defaults to 1).
API defaults: `max_evaluations` default 50,000 (max 200,000; ~58 us per evaluation measured); rules <= 1000; cart <= 200 lines. Examples in docs/examples are checked against the API by `test_documented_examples_still_match` (regenerate them if behaviour intentionally changes).

## S3-B outcome
- `docker` / `podman` / docker.sock are NOT available in the build environment -> `docker compose up --build` was **never executed**. Verified instead: `docker-compose.yml` parses (service `api`, port 8000:8000); a clean venv with ONLY `requirements.txt` + `app/` (what the image contains, no dev deps) starts uvicorn, `/health` 200, `/quote` -> 3400, and the Dockerfile HEALTHCHECK command (`urllib` GET /health) returns 200. The owner MUST run `docker compose up --build` on Windows and report any failure.
- README completed: prerequisites (mandatory vs optional), install/run, tests/harness, Docker, API usage (PowerShell + curl.exe) with real example, architecture + optimizer summary, DoD coverage table, known limitations, "another week", verification-status disclaimer. `docs/SETUP_GUIDE.md` gained an API/harness section. README says the design doc is "added in the next step" -> UPDATE that sentence in S3-C once DESIGN.md exists.

## S3-C outcome
`docs/DESIGN.md` + `docs/DESIGN.pdf` (2 pages measured), README sentence fixed, `docs/IMPLEMENTATION_STATUS.md` rewritten (was stale), inspection pass (compileall, TODO grep, clean-venv install + tests + harness on the final zip), final zip `P3_stage_03.zip`.

## ALL STAGES COMPLETE - remaining actions are the owner's
Run Docker on Windows, commit/push, rename zip to `FullName_P3.zip`, email before 28 Nov 2026 11:00 PM IST. Optional cleanup before sending: `PROGRESS.md`, `HANDOFF.md` are LLM-process notes and may be deleted from the submission.
