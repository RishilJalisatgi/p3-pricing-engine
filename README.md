# Aptos P3 - Promotion and Pricing Engine (Levels 1 + 2)

Prices a cart with the **lowest valid total** under JSON-defined promotions - using an exact (non-greedy) search, deterministic tie-breaks, an explanation trace, and exact (to the minor unit) order-discount allocation.

**Scope: Levels 1 and 2.** Level 1: rules in the request, `POST /quote`, 40 golden carts, explanation trace. Level 2: PostgreSQL-backed versioned rule sets with atomic publish, persisted quotes + replay, once-per-30-days claims safe across two replicas, a rule index + faster exact optimizer, and load/DoD harnesses - see section 3b. Simulation / property-based tests (Level 3) are deliberately **not** implemented - see [Known limitations](#known-limitations).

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

## 3b. Level 2 (in progress): PostgreSQL, two replicas
Level 2 adds a shared PostgreSQL store (versioned rule sets, persisted quotes, redemption claims). Without `DATABASE_URL` the service behaves exactly as Level 1 (stateless `POST /quote`). Database tests are marked `postgres` and are **skipped** when no server is reachable; to run them point `TEST_DATABASE_ADMIN_URL` at a server where the role can `CREATE DATABASE`, e.g. after `docker compose up -d postgres`:
```powershell
$env:TEST_DATABASE_ADMIN_URL = "postgresql://p3:p3@localhost:5432/postgres"
python -m pytest -q -rs
```
See `PROGRESS.md` for which Level 2 components are done.

**Versioned rule sets (L2-C2, needs `DATABASE_URL`; otherwise these endpoints return 503):**
```powershell
# publish = new immutable version that becomes active atomically
curl.exe -X POST http://localhost:8000/rule-sets -H "content-type: application/json" -d "@docs/examples/rule_sets/publish.json"
curl.exe http://localhost:8001/rule-sets/active   # other replica adopts it within ACTIVE_POLL_MS (default 200 ms)
curl.exe http://localhost:8000/rule-sets/1        # any old version, immutable
```
`/rule-sets/active` is served from a per-replica in-memory cache (no DB access); quoting uses the same cache.

**Persisted quotes and replay (L2-C3, needs `DATABASE_URL` and a published rule set):**
```powershell
curl.exe -X POST http://localhost:8000/quotes -H "content-type: application/json" -d "@docs/examples/quotes/create.json"   # 201, returns quote_id + rule_set_version
curl.exe http://localhost:8001/quotes/<quote_id>          # stored exactly as priced (any replica)
curl.exe http://localhost:8001/quotes/<quote_id>/replay   # re-prices under the STORED version; "match" must be true
```
`POST /quotes` takes only a cart (the active rule set supplies the rules and its version is recorded); it returns 409 until something is published. The Level 1 `POST /quote` (rules in the request) is unchanged.

**Once-per-30-days redemptions across replicas (L2-C4, needs `DATABASE_URL`):**
```powershell
curl.exe -X POST http://localhost:8000/quotes/<quote_id>/redeem -H "content-type: application/json" -d "{}"   # reserves claims (TTL default CLAIM_TTL_SECONDS=300s); loser returns redeemed=false + re-priced quote
curl.exe -X POST http://localhost:8001/quotes/<quote_id>/confirm   # locks the claim for window_days
curl.exe -X POST http://localhost:8001/quotes/<quote_id>/release   # releases a reserved (unconfirmed) claim early
```
Quoting remains read-only (`POST /quotes` reads live/confirmed claim history into `cart.customer.redemptions` before pricing so replay stays deterministic). Atomic claims happen at `/redeem` via one PostgreSQL `INSERT ... ON CONFLICT ... DO UPDATE ... WHERE ... RETURNING` per `(customer_id, rule_id)`, using `clock_timestamp()`. Abandoned reservations expire automatically after TTL without a background job.

**Rule index + faster exact optimizer (L2-C5):** pricing now goes through `app/engine/index.py` (rules indexed by sku/category; eligibility and matching lines resolved once per cart) and `app/engine/fast_optimizer.py`, which returns the identical result to the Level 1 exhaustive optimizer (kept untouched as the correctness oracle) unless the evaluation cap cuts the search short. Published rule sets also carry a compiled sku/category catalog (`CompiledRuleSet.relevant_rules`). Differential tests (`tests/test_optimizer_fast.py`, 325 tests) compare the fast path against the oracle on all 40 golden carts, random carts of every rule type, every `require=` re-search, and 500-rule carts. Measured locally (Python 3.11): a 500-rule catalogue priced for a 30-line cart takes ~2.2 ms median (full quote incl. trace); an adversarial 500-rules-over-60-SKUs stress optimizes in ~4 ms.

**Load test + Level 2 DoD harness (L2-C6, needs both replicas running):**
```powershell
python -m harness.check_level2   # mid-load publish (no mixed versions), replay of 200 quotes cross-replica, 200 concurrent redeems -> exactly 1 winner; exit 0 = all pass
python -m harness.load_test      # 500-rule catalogue, POST /quotes at 200 RPS for 20s across both replicas; reports achieved RPS + p50/p95/p99 (--profile for a pricing profile)
```
Both were run live in the build sandbox (PostgreSQL + two uvicorn replicas): `check_level2` passed all 14 checks; `load_test` results are in the limitations section above and `docs/IMPLEMENTATION_STATUS.md`.

## 4. Docker Compose
Start Docker Desktop (wait for "Engine running"), then:
```powershell
docker compose up --build
```
Compose now starts **PostgreSQL + two API replicas**: replica 1 at <http://localhost:8000/docs>, replica 2 at <http://localhost:8001/docs>. Stop with `Ctrl+C`, then `docker compose down` (add `-v` to also delete the database volume). The image contains only `app/` and the pinned runtime requirements; the container has a healthcheck on `/health`.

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
**Level 2: complete (C1-C6, see PROGRESS.md).** Persistence, atomic publish, quotes record their version, replay, 200 concurrent redemptions across two replicas, the rule index + faster exact optimizer, and the load + DoD harnesses (`python -m harness.load_test`, `python -m harness.check_level2`). Measured load results (2-CPU sandbox, load generator and both replicas sharing 2 cores): 50 RPS sustained with p95 17 ms; the 200 RPS target saturates that sandbox at ~160 RPS (p95 ~0.6 s) while in-process pricing is ~2.3 ms per quote - re-run `harness/load_test.py` on the target machine for its numbers.

## Known limitations
- **Level 3 not implemented:** no rule simulation; no property-based tests. Nth-visit still trusts the caller-supplied visit count; once-per-30-days is enforced across replicas at redeem time (L2-C4), but quoting alone reserves nothing.
- **Load target measured honestly:** `harness/load_test.py` at 200 RPS on a 2-CPU sandbox (client + 2 replicas on 2 cores) achieved ~160 RPS with p95 ~0.6 s (CPU-saturated; pricing itself ~2.3 ms/quote in-process, profile in `docs/IMPLEMENTATION_STATUS.md`). At 50 RPS the same setup gives p95 17 ms. The p95 < 50 ms at 200 RPS claim must be re-measured on the deployment machine.
- **Worst-case complexity is exponential** (large carts with many overlapping category-based bundle/buy pools). Mitigated by duplicate elimination and `max_evaluations` (API default 50,000, max 200,000, ~58 us/evaluation measured); optimality is only claimed when the search finishes.
- **Search-space definition:** promotions apply one after another, each taking the units it would take from the still-free ones (buy-x-get-y frees the *cheapest* eligible units). "Global optimum" means over that space. Stackable rules apply on each unit's remaining price in (priority, id) order; order-level rules apply sequentially on the running total.
- Semantics chosen where the PDF is silent (percent rounding half-up, `min_spend` checked after item discounts, naive timestamps treated as UTC, a redemption exactly 30 days old is eligible, future-dated redemption counts as inside the window, etc.) are listed in `docs/IMPLEMENTATION_GUIDELINES.md`.
- Refunds for returning *part of a line's quantity* are not modelled (a full-line refund = that line's `payable`).
- Docker Compose and the PowerShell instructions were not executed by the author (see top).
- Single process; no persistence, authentication or rate limiting.

## What I would do with another week
(Level 2 items that used to head this list - versioned rule sets, cross-replica redemption limits, rule indexing + load script - are done; see section 3b.)
1. **Re-measure p95 at 200 RPS on the deployment machine** (the 2-CPU build sandbox saturates at ~160 RPS with the load generator sharing the same cores); if it still misses, scale replicas/workers horizontally - replicas are stateless.
2. **Rule simulation** over historical carts and **property-based tests** (exact-sum spread, optimizer vs brute force on random rule sets) - Level 3.
3. Per-unit refunds for partial quantity returns; configurable rounding mode.
4. A sweeper/metrics view for expired claim reservations and publish/replay counters.

## Project documents
`docs/ASSESSMENT_REQUIREMENTS.md` (requirements, Level 1 vs 2/3), `docs/IMPLEMENTATION_GUIDELINES.md` (every decision), `docs/IMPLEMENTATION_STATUS.md`, `docs/SETUP_GUIDE.md`, `PROGRESS.md`, `HANDOFF.md`. Design document (2 pages): `docs/DESIGN.md` (PDF copy: `docs/DESIGN.pdf`).
