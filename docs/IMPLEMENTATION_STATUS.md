# Implementation Status

**Current checkpoint: Stage 02 COMPLETE - C1 (optimizer), C2 (trace), C3 (allocation), C4/C5 (40 golden carts, greedy proofs, determinism, harness) complete. **Stage 02 done; awaiting approval for Stage 03.** See PROGRESS.md / HANDOFF.md.**

## Completed
### Stage 00
Docs, FastAPI `GET /health` + Swagger, pytest, Dockerfile/compose, Windows setup guide + README.

### Stage 01 - promotion engine (no optimizer yet)
- Money and cart models (`money.py`, `models.py`), integer minor units, strict validation.
- JSON rule schema + validation for all 7 types (`rules.py`).
- Eligibility evaluation incl. Nth visit and once-per-30-days from caller-supplied data (`eligibility.py`).
- Candidate generation for every consuming type (`promotions.py`).
- Item-unit usage + exclusivity groups (`selection.py`).
- `price_selection` evaluator (consume -> stackable -> order phases) (`evaluate.py`).
- Tests for each promotion type, schema, eligibility, selection, evaluation.

## Stage 02 / C1 - optimizer core
`app/engine/optimizer.py` + `tests/test_optimizer.py`. (72 tests incl. 60 random brute-force cross-checks). 

## Stage 02 / C2 - trace
`app/engine/trace.py` + `tests/test_trace.py` (10 tests). 

## Stage 02 / C3 - allocation
`allocation.py`, `quote.py`, `tests/test_allocation.py` (109 tests). Full suite: **284 passed**. 

## Stage 02 / C4 - golden pack part 1
`tests/golden/golden_01_20.json` (20 hand-computed carts) + `tests/test_golden.py`. Full suite: **305 passed**. C5 (carts 21-40, greedy-failure carts, determinism, harness) pending.

## Test results (Stage 01)
`python -m pytest -q` -> **93 passed, 0 failed** (Linux, Python 3.12.3, 1 harmless Starlette/httpx deprecation warning).
Bug found and fixed during testing: evaluator split a unit's saving with unit weights instead of price weights (raised ValueError); also corrected one invalid test case.

## NOT verified
- Docker / Docker Compose never executed (no Docker in build environment).
- Windows PowerShell instructions not executed on Windows.

## Pending
- Stage 02: exact non-greedy optimizer (branch-and-bound), deterministic tie-break, explanation trace with rejected rules + reasons (`worse_total`), order-discount allocation across lines, 40 golden carts (>= 8 greedy-failure), brute-force cross-check test.
- Stage 03: `POST /quote`, API tests, Docker verified, design doc, README completion, harness scripts, final `FullName_P3.zip`.

## Known limitations (Stage 01)
- No optimizer: `evaluate.price_selection` prices a *given* selection only; nothing chooses the best one yet.
- No `POST /quote`. No order-discount line allocation yet.
- Candidate enumeration for category-based bundle/buy pools can grow combinatorially on large carts; Stage 02 will add the explicit search cap and `optimal: false` flag.
- Stackable rules cannot be buy_x_get_y/bundle_price (by design).

## Git reminder
Commit and push now (and at least every 2 hours). Suggested: `feat: stage 01 promotion engine (rule schema, 7 promotion types, eligibility, unit usage, exclusivity)`.

## Next checkpoint
Stage 02 (needs explicit approval).

## Stage 02 / C5 - golden pack part 2, determinism, harness
`golden_21_40.json` (9 greedy-failure carts, 4 tie-breaks, interactions), `tests/greedy.py`, `tests/test_determinism.py`, harness scripts. Full suite: **389 passed**. Docker still untested.
