# Implementation Status

**Current checkpoint: Stage 01 complete (awaiting approval for Stage 02).**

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

## Test results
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
