# HANDOFF (for another coding LLM)

**Project**: Aptos P3 promotion engine, Level 1 only. Python 3.12, FastAPI, Pydantic v2, pytest. Windows user; Docker untested. The owner does all Git operations - do NOT commit/push.

**Read first**: docs/ASSESSMENT_REQUIREMENTS.md, docs/IMPLEMENTATION_GUIDELINES.md (all decisions), PROGRESS.md, docs/IMPLEMENTATION_STATUS.md.

**Run tests**: `python -m pytest -q` (venv with `pip install -r requirements-dev.txt`). Current: 389 passed.

## Current state (after Stage 02 (ALL components C1-C5 done))
Done: Stage 00 skeleton + docs; Stage 01 engine (`money, models, rules, eligibility, promotions, selection, evaluate`); C1 `optimizer.py` (`optimize(cart, rules, max_evaluations, require=None) -> OptimizeResult|None`).
Done also: C2 `trace.py` (`build_trace`). Done also: C4/C5 golden carts G01-G40 (`tests/golden/*.json`, runner `tests/test_golden.py`, `tests/greedy.py`), `tests/test_determinism.py`, `harness/check_determinism.py`, `harness/check_sums.py`. Done also: C3 `allocation.py` (`allocate`) and `quote.py` (`price_cart`). Not done:, 40 golden carts (C4/C5), harness scripts, `POST /quote`, design doc, final README (Stage 03).

## Key APIs
- `parse_rules(list[dict])` -> rules; `Cart.model_validate({...lines, priced_at, customer})`.
- `optimize(cart, rules)` -> `.selection`, `.priced` (`Priced`: subtotal,total,discount,order_discount,line_net,applied[rule_id,kind,saving,units],skipped), `.optimal`, `.rejections` (static eligibility), `.eligible_ids`.
- `price_cart(cart, rules, version=None)` -> dict: trace fields + `lines[]` (list_amount,item_discount,order_discount,discount,payable) + `order_allocations[]`.
- `build_trace(cart, rules, result, version=None)` -> dict (see docs/IMPLEMENTATION_GUIDELINES.md, C2 section for reasons).
- Test helpers: `tests/helpers.py` (`mk_cart, L, rules_of, select`).

## Known issues / notes
- Optimizer is exhaustive DFS + dedup (not B&B); capped by `max_evaluations`; `optimal=False` when capped.
- One harmless Starlette/httpx DeprecationWarning in pytest output.
- Docker + PowerShell instructions never executed.
- Percent in rule JSON must have <= 2 decimals; money fields strict ints.

## EXACT NEXT TASK
Stage 02 is complete. WAIT for the owner's explicit approval, then do **Stage 03** as listed in PROGRESS.md (API `POST /quote`, API tests, Docker verification or honest 'untested', README, docs/DESIGN.md, final zips). Do not do Git operations.
