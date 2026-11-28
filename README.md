# Aptos P3 - Promotion and Pricing Engine

Repository (full commit history is in it, and in the `.git` folder of the submitted zip): https://github.com/RishilJalisatgi/p3-pricing-engine

Prices every cart at the **lowest valid total** under JSON-defined promotions: an exact (non-greedy) search, deterministic tie-breaks, an explanation trace, exact-to-the-cent order-discount spreading, versioned rule sets with atomic publish and replay, once-per-30-days limits safe across replicas, and read-only rule simulation.

**Scope: Levels 1, 2 and 3 are implemented.**

| Level | Delivered |
|---|---|
| 1 | 7 rule types, item-level use + exclusivity groups, exact optimizer, 40 golden carts, explanation trace, exact spread |
| 2 | PostgreSQL-backed versioned rule sets (atomic publish), persisted quotes + `/replay`, cross-replica once-per-30-days claims, rule index + fast exact optimizer, load and DoD harnesses |
| 3 | `POST /simulations` ("what would last week's orders have cost under this draft?"), Hypothesis property tests for the exact-sum spread |

Design document: [docs/DESIGN.md](docs/DESIGN.md).

## 1. Run it

```powershell
docker compose up --build
```
Starts PostgreSQL 16 and two API replicas sharing it:
- replica 1: <http://localhost:8000/docs>
- replica 2: <http://localhost:8001/docs>

Stop with `Ctrl+C`, then `docker compose down` (`-v` also deletes the database volume).

Smoke test (expected `final_total` = **3400**; greedy would give 4000):
```powershell
curl.exe -X POST http://localhost:8000/quote -H "content-type: application/json" -d "@docs/examples/01_greedy_is_wrong.request.json"
```

Without Docker (stateless `POST /quote` only; database endpoints return 503):
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:app --port 8000
```
Requires Python 3.12+. On Linux/macOS use `python3 -m venv .venv && source .venv/bin/activate` and `curl` instead of `curl.exe`.

## 2. Tests and harness

```powershell
# database tests need a server where the role can CREATE DATABASE, e.g. after `docker compose up -d postgres`:
$env:TEST_DATABASE_ADMIN_URL = "postgresql://p3:p3@localhost:5432/postgres"
python -m pytest -q                   # 1,145 tests; the 159 DB tests are SKIPPED (never silently passed) without a DB

python -m harness.check_determinism   # same cart x 1,000 -> identical total + trace
python -m harness.check_sums          # line discounts sum exactly (40 golden + 500 random carts)

# need both replicas running (docker compose up):
python -m harness.check_level2        # mid-load publish, replay of 200 quotes cross-replica, 200 concurrent redeems -> 1 winner
python -m harness.check_simulation    # POST /simulations vs an independent calculation; read-only guarantees
python -m harness.load_test           # 500 rules, 200 RPS for 20 s over both replicas; p50/p95/p99
```
Every script exits 0 on success. Details: [harness/README.md](harness/README.md).

### Verified results
| Check | Result |
|---|---|
| Full test suite (PostgreSQL 16) | **1,145 passed, 0 skipped** (986 without a DB + 159 DB tests) |
| 40 golden carts (9 where greedy is wrong) | all match; also over HTTP |
| Determinism (1,000 runs) / exact sums (540 quotes) | OK / OK |
| `check_level2` (2 replicas) | **14/14**: 0 mixed versions under mid-load publish; replay 200/200 `match=true` on the other replica; 200 concurrent redeems -> **exactly 1 winner**, 199 losers re-priced without the offer |
| `check_simulation` | OK: active rules give zero delta; drafts match an independent integer calculation; nothing published or claimed |
| `load_test`, 200 RPS, 500 rules, run **inside the compose network** | **199.9 RPS, p50 16.8 ms, p95 36.4 ms, 0 errors** (about 27% headroom) |
| `load_test`, 200 RPS, from a Windows host through Docker Desktop's port proxy | p50 ~27 ms, p95 52-88 ms: the proxy adds ~11 ms at p50 and ~30 ms at p95 (measurement path, not the application) |
| `load_test`, 50 RPS, 1-CPU Linux machine (everything on one core) | p95 10.2 ms; 200 RPS is CPU-bound there (~128 RPS) |

Server service time is ~4 ms per request: pricing ~1.3-2 ms (30-line cart, 500 rules), one INSERT + commit, one-pass response serialisation. The 200 RPS result depends on running the load generator off the replicas' cores and, on Windows, inside the compose network.

## 3. API

| Endpoint | Purpose |
|---|---|
| `POST /quote` | Level 1: price a cart with the rules **in the request**. Stateless, read-only |
| `POST /rule-sets` | Publish an immutable version; it becomes active atomically (201) |
| `GET /rule-sets/active`, `GET /rule-sets/{version}` | Read the active / any old version |
| `POST /quotes` | Price a cart under the **active** version; stores cart + version + result (201). 409 until something is published |
| `GET /quotes/{id}` | The quote exactly as priced (any replica) |
| `GET /quotes/{id}/replay` | Re-price the stored cart under the **stored** version; `match` must be true |
| `POST /quotes/{id}/redeem` | Atomically reserve once-per-30-days claims. A loser gets `redeemed=false` and a re-priced quote without the offer |
| `POST /quotes/{id}/confirm`, `/release` | Lock the claim for the window / free a reservation early |
| `POST /simulations` | Read-only what-if over stored quotes (needs a database) |
| `GET /health`, `GET /ready` | Liveness / readiness (database reachable, migrations applied) |

Money is **integer minor units** (floats are rejected). Errors use one envelope `{error, message, details[{field, message}]}`: 422 invalid, 404 unknown, 409 conflict, 429 + `Retry-After` busy, 503 no database.

**Rule types:** `percentage_discount`, `fixed_discount`, `buy_x_get_y`, `bundle_price`, `order_threshold`, `nth_visit`, `once_per_30_days`. Common fields: `id`, `priority`, `exclusivity_group`, `stackable`.

**Two-replica walkthrough:**
```powershell
curl.exe -X POST http://localhost:8000/rule-sets -H "content-type: application/json" -d "@docs/examples/rule_sets/publish.json"
curl.exe http://localhost:8001/rule-sets/active            # the other replica adopts it within ACTIVE_POLL_MS (200 ms)
curl.exe -X POST http://localhost:8000/quotes -H "content-type: application/json" -d "@docs/examples/quotes/create.json"
curl.exe http://localhost:8001/quotes/<quote_id>/replay     # re-priced under the stored version; match=true
curl.exe -X POST http://localhost:8000/quotes/<quote_id>/redeem -H "content-type: application/json" -d "{}"
curl.exe -X POST http://localhost:8001/quotes/<quote_id>/confirm
curl.exe -X POST http://localhost:8000/simulations -H "content-type: application/json" -d "@docs/examples/simulations/simulate.json"
```
More request/response pairs (exclusivity + order-discount spread, once-per-30-days blocked, invalid request) are in `docs/examples/`.

**Trace example (the "greedy is wrong" cart):**
```json
{ "version": 12, "optimal": true, "subtotal": 5000, "final_discount": 1600, "final_total": 3400,
  "applied":  [ {"rule": "Y", "kind": "unit", "units": ["shirt#1", "shirt#2"], "saving": 1600} ],
  "rejected": [ {"rule": "X", "reason": "worse_total", "detail": "best_total_with_rule=4000;units_consumed_by=Y"} ] }
```
Rejection reasons: `ineligible`, `threshold_not_met`, `exclusive_with:<id>`, `worse_total`, `tie_break_lost`, `no_effect`, `no_beneficial_application`, `not_selected_search_limit`.

## 4. How it works (full reasoning in [docs/DESIGN.md](docs/DESIGN.md))

```
HTTP (FastAPI)   main.py, schemas.py            validation, error envelope
   +-- quotes.py, claims.py, rulesets.py, simulation.py, orders.py    state in PostgreSQL (psycopg pool)
   +-- engine/  (pure Python, never imports FastAPI - enforced by a test)
         index.py + fast_optimizer.py   rule index; exact search with admissible-bound pruning
         optimizer.py                   Level 1 exhaustive search, kept as the correctness oracle
         promotions / selection / evaluate / eligibility    rules, legality, pricing order
         trace.py, allocation.py, money.py                  explanation, exact spread, integer money
         simulate.py                    batch re-pricing for simulations
harness/   load, DoD and invariant checkers (separate from application code)
```
- **Exact stacking:** depth-first search over every legal selection (a unit is used by at most one non-stackable promotion; one rule per exclusivity group), with duplicate-state elimination, admissible-bound pruning and dominance pruning. All legal subsets of stackable/order-level rules are priced at every node, because a stackable discount can push the subtotal under a spend threshold. Tie-break: lowest total, then higher priorities, then lower rule ids, then canonical unit list. Work is capped by `max_evaluations`; when hit, the answer says `"optimal": false`.
- **Pricing never waits on the database:** each worker caches compiled rule-set versions and polls only the active-version pointer. Rules are indexed by SKU/category so only relevant ones are evaluated.
- **Atomic publish:** insert the version and move the singleton active pointer in one transaction under a PostgreSQL advisory lock. Every quote records the version it used; replay re-prices under it.
- **Once per 30 days:** quoting reserves nothing. The claim is taken at `/redeem` with one atomic `INSERT ... ON CONFLICT DO UPDATE ... WHERE <free or expired> RETURNING` per `(customer, rule)`, using the database clock. Abandoned reservations expire after `CLAIM_TTL_SECONDS` with no background job.
- **Exact spread:** each order-level discount is split across lines in proportion to what each line still costs, largest remainder, ties to the last line (1,000 over three equal lines = 333/333/334). A full-line refund is that line's `payable`.

### Configuration
| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | unset | PostgreSQL URL. Unset = stateless Level 1 mode |
| `ACTIVE_POLL_MS` | 200 | How often a worker adopts a version published elsewhere |
| `CLAIM_TTL_SECONDS` | 300 | Lifetime of an unconfirmed once-per-30-days reservation |
| `QUOTE_SYNC_COMMIT` | on | `off` skips the WAL fsync wait for the quote INSERT only |
| `DB_POOL_MIN` / `DB_POOL_MAX` / `DB_CONNECT_TIMEOUT` | 1 / 10 / see `app/db.py` | Connection pool per worker |
| `WEB_CONCURRENCY` | 2 (Dockerfile) | uvicorn worker processes per replica |

## 5. Rule simulation (`POST /simulations`)
Re-prices **stored quotes** from a time window under a **draft** rule list (inline JSON, or an existing `base_version`) and compares with what was actually quoted. Strictly read-only: a draft is never saved or published, no claim is taken, no quote is written.
- Window: `since` (+ optional `until`, exclusive) or `last_days`. Optional `limit` (<= 20,000, default 5,000), `top_n`, `max_evaluations`, `include_orders`.
- Baseline = the stored quote (its cart, including the once-per-30-days history it was quoted with), so simulating the same rules gives a zero delta.
- Errors: 422 (bad rules/input, with field paths), 404 (unknown version), 429 + `Retry-After: 5` (a simulation is already running on that worker), 503 (no database).
- Cost ~0.85 ms/order (5,000 orders ~4 s). It **competes with live quoting for CPU** (1-CPU test: quote p95 ~10.7 ms -> ~50 ms during a 510-order run). Run it off-peak or on a separate replica. The busy gate is per worker process.

## 6. Assumptions (where the assessment is silent)
- Priority is only a tie-break, never a reason to pick a worse total. `buy_x_get_y` and `bundle_price` cannot be stackable; order-level rules never consume units.
- Percent discounts use at most 2 decimals, converted to basis points; rounding is half-up: `(amount*bps + 5000) // 10000`.
- `min_spend` for an order threshold is checked on the subtotal **after** unit-level discounts.
- Naive timestamps are UTC. A redemption exactly 30 days old is eligible; a future-dated redemption counts as inside the window.
- Promotions apply one after another, each taking the still-free units it would take (buy-x-get-y frees the cheapest eligible units); "global optimum" means over that space. Stackable rules apply on each unit's remaining price in (priority, id) order; order-level rules apply sequentially on the running total.
- The DoD items about publish-under-load, 200 concurrent redemptions and p95 are treated as Level 2.

## 7. Known limits
- **Latency target:** p95 < 50 ms at 200 RPS holds when the load is generated inside the compose network (36.4 ms). From a Windows host through Docker Desktop's port proxy it reads 52-88 ms (proxy overhead). A 1-CPU machine cannot reach 200 RPS with the load generator and replicas on one core. Scale with replicas x workers; keep workers x replicas x `DB_POOL_MAX` (2 x 2 x 10 = 40 as shipped) under PostgreSQL `max_connections` (default 100).
- **Worst-case search is exponential** (many overlapping category-based bundle/buy pools). Bounded by `max_evaluations` (default 50,000, max 200,000); optimality is claimed only when the search finishes.
- **Dense-catalogue trace cost:** if hundreds of rules are all eligible for one cart, the per-rule "why rejected" re-searches dominate (500 rules over 60 SKUs: optimize ~4 ms, full quote ~1.9 s). Catalogue-shaped sets (few rules per SKU) quote in ~2 ms.
- **Publish adoption is eventual:** a worker can price with the previous version for up to one `ACTIVE_POLL_MS` after a publish elsewhere. Quotes always record the version actually used and never mix versions, so replay stays exact. No rollback endpoint: republish old rules as a new version.
- **Durability:** the default is a full commit. `QUOTE_SYNC_COMMIT=off` can lose the last few hundred ms of quote inserts on a database crash (claims and rule sets are always fully durable). Turning it off did not change p95 in testing, so it stays on.
- **Trusted inputs:** `nth_visit` trusts the caller-supplied visit count. Quoting reserves nothing; the once-per-30-days limit is enforced at `/redeem`.
- **Simulation** covers only traffic stored through `POST /quotes`; capped at 20,000 orders per run; stored carts that no longer validate are skipped and counted.
- Refunds for part of a line's quantity are not modelled (a full-line refund is that line's `payable`).
- No authentication or rate limiting.

## 8. What I would do with another week
1. Run simulations as a queued job on a separate replica, with a cluster-wide busy gate.
2. Property-based tests of the optimizer against a brute force on random rule sets (today: 60 random carts vs brute force plus 325 differential tests vs the oracle).
3. Make the trace's rejection evidence cheap on dense catalogues by sharing the search tree instead of re-searching per rule.
4. Per-unit refunds for partial-quantity returns; configurable rounding mode.
5. Metrics: publish/replay counters, expired-reservation counts, p95 per endpoint; delete old `released` claims.
6. Authentication on publish and simulation; a compose profile with an in-network