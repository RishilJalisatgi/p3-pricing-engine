# HANDOFF (for another coding LLM)

**Project**: Aptos P3 promotion engine. Python 3.12 (also tested on 3.14 on Windows; C5 sandbox ran 3.11), FastAPI, Pydantic v2, psycopg3 + PostgreSQL 16, pytest. The owner does all Git operations - NEVER commit/push.

**Level 1 is COMPLETE and must keep working** (rules in request, `POST /quote`, 40 golden carts, harness). Level 2 is being added incrementally on top (see PROGRESS.md for the component table, docs/IMPLEMENTATION_GUIDELINES.md "LEVEL 2" for all decisions). Do NOT implement Level 3 (simulation, property-based tests).

**Read first**: PROGRESS.md, docs/IMPLEMENTATION_GUIDELINES.md (L2 architecture decisions 1-7 + per-component sections), docs/ASSESSMENT_REQUIREMENTS.md.

## Running tests
`python -m pytest -q`. DB tests (marker `postgres`) need a reachable server: env `TEST_DATABASE_ADMIN_URL` (e.g. `postgresql://p3:p3@localhost:5432/postgres` after `docker compose up -d postgres`; role must be able to CREATE DATABASE); otherwise they SKIP. Each test gets a fresh throw-away database via fixtures `fresh_db_url` / `db` (tests/conftest.py).
Current: **857 passed** with Postgres (**793 passed, 64 skipped** without).

## Current state (after L2-C6 - Level 2 COMPLETE)
Done:
- Level 1 engine + API (`app/engine/*`, `POST /quote`, 40 golden carts, harness)
- L2-C1 persistence (`app/db.py`, `app/migrations.py`, lifespan, `/health`, `/ready`, compose with `postgres` + `api1:8000` + `api2:8001`)
- L2-C2 versioned rule sets (`app/rulesets.py`, `POST /rule-sets`, `GET /rule-sets/active`, `GET /rule-sets/{version}`)
- L2-C3 persisted quotes (`app/quotes.py`, migration 2 `quotes`, `POST /quotes`, `GET /quotes/{id}`, `GET /quotes/{id}/replay`)
- L2-C4 cross-replica once-per-30-days claims (`app/claims.py`, migration 3 `offer_claims`, `POST /quotes/{id}/redeem`, `POST /quotes/{id}/confirm`, `POST /quotes/{id}/release`)
- L2-C5 rule index + faster exact optimizer (`app/engine/index.py`, `app/engine/fast_optimizer.py`, `RuleCatalog` on `CompiledRuleSet`, `tests/test_optimizer_fast.py`).
- L2-C6 load + DoD harnesses (`harness/load_test.py`, `harness/check_level2.py`, scenarios in `harness/_common.py`, `tests/test_harness_level2.py`). Live-verified in the sandbox: DoD 14/14 PASS; load 50 RPS p95 17.2 ms, 200 RPS target missed on the 2-CPU sandbox (~160 RPS ceiling, pricing ~2.3 ms/quote) - re-measure on the target machine.

Key APIs:
- `price_cart(cart, rules, version, max_evaluations, fast=True)` - fast exact path by default; `fast=False` is the Level 1 oracle. `optimize_fast` must equal `optimize` (selection/priced/optimal/eligible/rejections) whenever not capped; only `evaluations`/`nodes` may differ.
- `app.state.claims` (`ClaimService`: `history(customer_id)`, `reserve(...)`, `reserve_many(...)`, `confirm(quote_id, expected_rules)`, `release(quote_id)`).
- `app.state.quotes` (`QuoteService`: `create(cart, max_evaluations)` merges DB claim history into `cart.customer.redemptions` when `customer_id` is set and active set has `OncePer30Days` rules before pricing and storing; `get(id)`, `replay(id)`, `redeem(id, ttl_seconds)`, `confirm(id)`, `release(id)`).
- `Database.from_env()` (None when `DATABASE_URL` unset => stateless), `db.connection()` (one transaction), `app.state.rulesets` (`RuleSetCache`: `current()` with ZERO DB access, `get(version)` cached for replay), `CompiledRuleSet.relevant_rules(cart)` (catalog relevance filter; never excludes an eligible rule).

## Known issues / notes
- `docker compose up --build` WAS executed and verified on Windows Docker Desktop for L2-C4 (`postgres` + `api1:8000` + `api2:8001`, 200 concurrent redemptions -> 1 winner, 199 losers re-priced, confirm + replay). NOT re-run for C5 (no Docker in that sandbox; C5 verified against a real PostgreSQL in-sandbox + full test suite). Owner: re-run compose once.
- One harmless Starlette/httpx DeprecationWarning suppressed by `pytest.ini`.
- Level 1 `app/engine/optimizer.py` is the correctness oracle; do not rewrite it. `app/engine` must stay free of FastAPI imports (`test_engine_package_does_not_import_fastapi`). Trace rejection evidence goes through the injectable `optimizer` param of `build_trace` (fast path passes `optimize_fast`).
- Fast optimizer pruning safety rules (do not weaken): bound pruning only on strictly-worse bound; dominance pruning (same matching lines/priority/group, discount >= everywhere, smaller id on exact tie) disabled when an eligible `order_threshold` flag exists and never for the `require`d rule. Mutation check on file: changing per-unit bound pruning to `>=` fails `test_fast_tie_break_winner_is_not_the_greedy_first_found`.
- Known latency caveat: if hundreds of rules are all eligible for one cart, the trace's per-rule `require=` evidence re-searches dominate (dense 500-over-60-SKU stress: optimize ~4 ms but full quote ~1.9 s). Catalogue-shaped sets (few rules per SKU) price a full quote in ~2 ms. C6's load test uses the catalogue shape.
- No rule-set rollback endpoint by design (republish old rules as a new version).
- A replica can price with the previous version for up to one poll interval (`ACTIVE_POLL_MS`) after a publish elsewhere; quotes record the version actually used.
- `POST /quotes` returns 409 until a rule set is published.
- Test-only quirk: `app` is one global FastAPI object, so in-process `TestClient` tests cannot run two lifespans at once; cross-replica behaviour is tested at store/service level and with Docker Compose (`api1` + `api2`).

## Perf pass (post-C6, done)
Per-request CPU optimizations, all semantics-preserving (differential + new `tests/test_prepared_rules.py` 92 tests prove the prepared path identical): `PreparedRules` descriptors on `CompiledRuleSet` reused via `price_cart(prepared=...)` (identity-checked in `PreparedRules.matches`, so no stale/cross-version reuse), relevance fast path in `RuleIndex.build`, `lru_cache`d `percent_to_bps`, subtotal read once + suffix-sum bound + child-bound pruning in the per-unit search, single-unit split fast path, no dumps/loads round-trip in `QuoteService._price_and_store`. Sandbox: `price_cart` 2.19 -> 1.30 ms (prepared), sequential POST /quotes 8.07 -> 5.57 ms, final load runs LOAD OK (p95 48.6/49.7 ms at ~200 RPS, 0 errors; p95 fluctuates with sandbox host load). Suite: 949 passed with PG / 885+64 without. Owner should re-run `harness.load_test` on the Docker machine vs the 172.9 RPS / p95 441.7 ms baseline.

## EXACT NEXT TASK
**Level 2 is complete.** Remaining work is owner-side submission only (see "Exact next steps (owner / submission)" in PROGRESS.md): re-run `docker compose up --build` + `python -m harness.check_level2` + `python -m harness.load_test` (200 RPS) on the target machine and record the p95; regenerate `docs/DESIGN.pdf` from the updated DESIGN.md if the PDF is submitted (keep 2 pages); rename the final ZIP to `FullName_P3.zip` and email it before **28 Nov 2026, 11:00 PM IST**. Do NOT start Level 3 (simulation, property-based tests) without explicit instruction.
