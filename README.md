# Aptos P3 - Promotion and Pricing Engine (Level 1)

Prices a cart with the **lowest valid total** under JSON-defined promotions - using an exact (non-greedy) search, deterministic tie-breaks, an explanation trace, and exact (to the minor unit) order-discount allocation.

**Scope: Level 1 only.** Versioned rule sets, replay, cross-replica redemption limits, p95 load targets (Level 2) and simulation / property-based tests (Level 3) are deliberately **not** implemented - see [Known limitations](#known-limitations).

> **Verification status (honest summary):** the full test suite passes on Linux/Python 3.12 (see below). `docker compose up --build` has **not been executed** by the author of this README (no Docker in the build environment); only the container contents were reproduced in a clean virtualenv. The Windows PowerShell steps are written from knowledge of the tooling and were not run on Windows. Please run both once before submitting.

## 1. Prerequisites (Windows PowerShell)
| Software | Needed? | Why |
|---|---|---|
| Python 3.12+ | **Mandatory** | run the app and tests |
| Git | **Mandatory** | the assessment requires GitHub commits at least every 2 hours |
| Docker Desktop | **Mandatory for the Docker deliverable**; optional for local runs | `docker compose up --build` |
| VS Code, Postman | Optional | editor / API client (Swagger UI is enough) |

Full step-by-step guide with troubleshooting: **[docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)**.
```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Git.Git
winget install -e --id Docker.DockerDesktop
# close and reopen PowerShell, then:
py --version; git --version; docker --version
```

## 2. Install and run locally
From the project folder (the one containing `pytest.ini`):
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```
Swagger UI: <http://localhost:8000/docs> (POST /quote has the PDF example pre-filled - click *Try it out*). Health: <http://localhost:8000/health>.

## 3. Run tests and harness checks
```powershell
python -m pytest -q                      # full suite (458 tests at the time of writing)
python -m pytest tests/test_golden.py -q # the 40 golden carts + greedy proofs
python -m harness.check_determinism      # G21/G35/G40 priced 1,000 times each: identical total and trace
python -m harness.check_sums             # line discounts sum exactly (40 golden + 500 random carts)
```

## 4. Docker Compose
Start Docker Desktop (wait for "Engine running"), then:
```powershell
docker compose up --build
```
Open <http://localhost:8000/docs>. Stop with `Ctrl+C`, then `docker compose down`. The image contains only `app/` and the pinned runtime requirements; the container has a healthcheck on `/health`.

## 5. API usage
**`POST /quote`** - body: `cart`, `rules`, optional `rule_set_version` (echoed in the trace) and `max_evaluations`. Money is **integer minor units**. Quoting is read-only.

PowerShell (note: use `curl.exe`, plain `curl` is an alias for `Invoke-WebRequest`):
```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/quote -ContentType "application/json" `
  -Body (Get-Content docs\examples\01_greedy_is_wrong.request.json -Raw) | ConvertTo-Json -Depth 10
curl.exe -X POST http://localhost:8000/quote -H "content-type: application/json" -d "@docs/examples/01_greedy_is_wrong.request.json"
```
Request (the PDF's "greedy is wrong" cart - 2 shirts at 20.00, 1 cap at 10.00):
```json
{ "rule_set_version": 12,
  "cart": { "priced_at": "2026-11-28T10:00:00Z",
            "lines": [ {"sku": "shirt", "unit_price": 2000, "qty": 2}, {"sku": "cap", "unit_price": 1000, "qty": 1} ] },
  "rules": [
    {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
    {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40} ] }
```
Response (abridged; full file in `docs/examples/01_greedy_is_wrong.response.json`):
```json
{ "version": 12, "optimal": true, "subtotal": 5000, "final_discount": 1600, "final_total": 3400,
  "applied":  [ {"rule": "Y", "kind": "unit", "units": ["shirt#1", "shirt#2"], "saving": 1600} ],
  "rejected": [ {"rule": "X", "reason": "worse_total", "detail": "best_total_with_rule=4000;units_consumed_by=Y"} ],
  "lines": [ {"line_id": "shirt", "list_amount": 4000, "item_discount": 1600, "order_discount": 0, "discount": 1600, "payable": 2400},
             {"line_id": "cap", "list_amount": 1000, "item_discount": 0, "order_discount": 0, "discount": 0, "payable": 1000} ],
  "order_allocations": [] }
```
More examples (with real responses) in `docs/examples/`: exclusivity + order-level discount spread, once-per-30-days blocked, and an invalid request (HTTP 422 with `error`, `details[{field,message}]`).

**Rule types** (`type`): `percentage_discount`, `fixed_discount`, `buy_x_get_y`, `bundle_price`, `order_threshold`, `nth_visit`, `once_per_30_days`. Common fields: `id`, `priority`, `exclusivity_group`, `stackable`. Schema details and every semantic decision: [docs/IMPLEMENTATION_GUIDELINES.md](docs/IMPLEMENTATION_GUIDELINES.md).

**What the caller must supply** (the engine stores nothing): `cart.priced_at`; for `nth_visit` -> `cart.customer.visits_this_month` (including the visit being priced); for `once_per_30_days` -> `cart.customer.customer_id` and `cart.customer.redemptions` (`{rule_id: time of last redemption}`).

**Rejection reasons** in the trace: `ineligible` (+detail), `threshold_not_met`, `exclusive_with:<id>`, `worse_total`, `tie_break_lost`, `no_effect`, `no_beneficial_application`, `not_selected_search_limit`.

## 6. Architecture overview
```
HTTP  POST /quote, GET /health            app/main.py, app/schemas.py   (validation, error mapping)
        |
        v
app/engine/   (pure Python; never imports FastAPI - enforced by a test)
  quote.py       price_cart = optimize + trace + allocate
  optimizer.py   exact search over legal selections + deterministic tie-break + evaluation cap
  promotions.py  candidate generation per rule type (state-dependent: uses still-free units)
  selection.py   unit usage + exclusivity rules (immutable Selection)
  evaluate.py    prices a selection: consuming rules -> stackable -> order-level
  eligibility.py static gates (nth visit, 30-day window, items present, threshold)
  rules.py / models.py / money.py   JSON rule schema, cart models, integer money + exact split
  trace.py / allocation.py          explanation trace; order-discount spread across lines
tests/ (458)   unit, optimizer vs brute force, 40 golden carts, greedy proofs, determinism, API
harness/       check_determinism.py, check_sums.py
```
**Optimizer in one paragraph:** exhaustive depth-first search over every legal selection (each node = a set of applied promotions; units consumed once; exclusivity groups respected), with duplicate-state elimination and, at every node, every legal subset of the stackable/order-level rules (a stackable discount can push the subtotal under a spend threshold, so "more discounts" is not always better). The best node is chosen by a total order: lowest total, then higher priorities, then lower rule ids, then canonical unit list - so identical input always gives identical output. Worst case is exponential; a hard cap `max_evaluations` bounds work, and if it is hit the response says `"optimal": false` (we never claim global optimality then).

## 7. Level 1 Definition-of-Done coverage
| Item (from the PDF) | Where it is verified |
|---|---|
| All 40 golden carts give the expected total, incl. those where greedy is wrong | `tests/test_golden.py` (40 hand-computed carts; **9** greedy-failure carts G21-G29, each proven worse under two naive greedy implementations in `tests/greedy.py`); also over HTTP in `tests/test_api.py` |
| Same cart priced 1,000 times gives the same total and trace | `tests/test_determinism.py`, `python -m harness.check_determinism` |
| Line discounts add up exactly to the total discount (1000 over 3 lines = 333/333/334) | `tests/test_allocation.py` (incl. 100 random carts), `tests/test_money.py`, `python -m harness.check_sums` |
| Explanation trace (applied, units, savings, rejected + reason, version) | `tests/test_trace.py`, API tests |
| Optimizer exactness | `tests/test_optimizer.py` (60 random carts vs an independent brute force) |
**Not covered because they are Level 2:** version publish under load / replay of 200 old quotes, 200 concurrent redemptions across two replicas, p95 < 50 ms load script.

## Known limitations
- **Level 2/3 not implemented:** no rule-set versioning, atomic publish or `/quotes/{id}/replay` (the `rule_set_version` is only echoed); no persisted redemptions - once-per-30-days and Nth-visit trust the data the caller sends; no load test or p95 claim; no simulation; no property-based tests.
- **Worst-case complexity is exponential** (large carts with many overlapping category-based bundle/buy pools). Mitigated by duplicate elimination and `max_evaluations` (API default 50,000, max 200,000, ~58 us/evaluation measured); optimality is only claimed when the search finishes.
- **Search-space definition:** promotions apply one after another, each taking the units it would take from the still-free ones (buy-x-get-y frees the *cheapest* eligible units). "Global optimum" means over that space. Stackable rules apply on each unit's remaining price in (priority, id) order; order-level rules apply sequentially on the running total.
- Semantics chosen where the PDF is silent (percent rounding half-up, `min_spend` checked after item discounts, naive timestamps treated as UTC, a redemption exactly 30 days old is eligible, future-dated redemption counts as inside the window, etc.) are listed in `docs/IMPLEMENTATION_GUIDELINES.md`.
- Refunds for returning *part of a line's quantity* are not modelled (a full-line refund = that line's `payable`).
- Docker Compose and the PowerShell instructions were not executed by the author (see top).
- Single process; no persistence, authentication or rate limiting.

## What I would do with another week
1. **Versioned rule sets (Level 2):** immutable versions in Postgres, atomic publish by flipping one "active version" row, every quote stores its version, `GET /quotes/{id}/replay`.
2. **Redemption limits across replicas:** reserve the once-per-30-days claim with a unique-constraint / conditional insert at redeem time, a TTL on reservations for abandoned orders, release on cancel; quoting stays read-only.
3. **Latency:** index/compile rules by SKU and category so only relevant rules are evaluated, add a real branch-and-bound upper bound, and a load script reporting p95 at 200 RPS with 500 rules and a profile if it misses.
4. **Rule simulation** over historical carts and **property-based tests** (exact-sum spread, optimizer vs brute force on random rule sets).
5. Per-unit refunds for partial quantity returns; configurable rounding mode.

## Project documents
`docs/ASSESSMENT_REQUIREMENTS.md` (requirements, Level 1 vs 2/3), `docs/IMPLEMENTATION_GUIDELINES.md` (every decision), `docs/IMPLEMENTATION_STATUS.md`, `docs/SETUP_GUIDE.md`, `PROGRESS.md`, `HANDOFF.md`. Design document (2 pages): `docs/DESIGN.md` (PDF copy: `docs/DESIGN.pdf`).
