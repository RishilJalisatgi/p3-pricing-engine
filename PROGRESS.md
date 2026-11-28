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

## Remaining: Stage 03 (needs owner approval)
1. `app/schemas.py` + `POST /quote` in `app/main.py`: body {cart, rules, rule_set_version?, max_evaluations?}; wrap `app.engine.quote.price_cart`; map pydantic/ValueError to 422 with readable messages; response = price_cart dict. Keep `GET /health`.
2. API tests (`tests/test_api.py`): health, quote happy path (PDF example -> 3400, trace), malformed JSON/invalid rules -> 422, determinism through HTTP, example requests saved in `docs/examples/*.json` (and used by a test).
3. Docker: verify `docker compose up --build` if Docker is available (it was NOT in the build environment so far); otherwise state clearly that it is untested.
4. README completion (architecture, API usage with examples, known limitations, what I'd do with another week, how Level 1 DoD items map to tests), `docs/DESIGN.md` (1-2 pages: component diagram, data model, algorithm + complexity, determinism, failure modes, assumptions, left out), final zip `FullName_P3.zip` + `P3_stage_03.zip`.
