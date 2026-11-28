# PROGRESS

Rule: no Git operations by the assistant; the owner commits/pushes.
**Level 1: COMPLETE** (458 tests, final zip `P3_stage_03.zip`). **Level 2: COMPLETE** (C1-C6 done; zip `P3_L2_C6.zip`).

## Level 2 components
| Component | Status | Tests |
|---|---|---|
| L2-C1 Persistence foundation (Postgres pool, migrations, lifespan, /ready, compose with 2 replicas) | DONE | tests/test_db.py: 10 passed |
| L2-C2 Versioned rule sets: atomic publish, active pointer, compiled cache + background refresh, publish/read endpoints | DONE | tests/test_rulesets.py: 15 passed, tests/test_rulesets_api.py: 13 passed |
| L2-C3 Persisted quotes + replay (`POST /quotes`, `GET /quotes/{id}`, `GET /quotes/{id}/replay`) | DONE | tests/test_quotes.py: 10 passed, tests/test_quotes_api.py: 8 passed |
| L2-C4 Once-per-30-days across replicas (reserve/confirm/release, TTL, loser repriced) | DONE | tests/test_claims.py: 8 passed, tests/test_claims_api.py: 6 passed |
| L2-C5 Rule index + faster exact optimizer (differential tests vs current optimizer) | DONE | tests/test_optimizer_fast.py: 325 passed |
| L2-C6 Load script (p95 + profile), DoD harness (mid-load publish, replay 200, 200 concurrent redemptions x 2 replicas), README/design/final zip | DONE | tests/test_harness_level2.py: 4 passed; live: DoD 14/14 PASS, load measured (see C6 files) |

Full suite after C6: **857 passed** with PostgreSQL reachable; **793 passed + 64 skipped** without (DB tests skip, never silently pass). (After C5: 853 / 789+64; after C4: 528 / 464+64; after C3: 514 / 463+51; after C2: 496 / 462+34; after C1: 468 / 460+8.)

## C1 files
NEW `app/db.py`, `app/migrations.py`, `tests/conftest.py`, `tests/test_db.py`; UPDATED `app/main.py` (lifespan, /health db field, /ready), `requirements.txt` (+psycopg[binary]==3.3.9, psycopg-pool==3.3.3), `docker-compose.yml` (postgres + api1:8000 + api2:8001), `pytest.ini` (marker), docs.

## C2 files
NEW `app/rulesets.py`, `tests/test_rulesets.py`, `tests/test_rulesets_api.py`; UPDATED `app/main.py`, `app/schemas.py`, `docker-compose.yml` (`ACTIVE_POLL_MS`), README 3b, `docs/examples/rule_sets/publish.json`, docs.

## C3 files
NEW `app/quotes.py`, `tests/test_quotes.py`, `tests/test_quotes_api.py`, `docs/examples/quotes/create.json`; UPDATED `app/migrations.py` (migration 2), `app/main.py`, `app/schemas.py`, README 3b/limitations, docs.

## C4 files
NEW `app/claims.py` (`ClaimService`, `OfferClaim`, `ClaimConflict`), `tests/test_claims.py`, `tests/test_claims_api.py`; UPDATED `app/migrations.py` (migration 3 `offer_claims`), `app/quotes.py` (`QuoteService.create` merges DB history for `once_per_30_days`, `redeem`/`confirm`/`release`, loser re-pricing), `app/schemas.py` (`RedeemRequest`, `RedeemResponse`, `ClaimStatusResponse`), `app/main.py` (`POST /quotes/{quote_id}/redeem`, `/confirm`, `/release`), `docker-compose.yml` (`CLAIM_TTL_SECONDS`), docs.
Verified live with real Docker Compose (`postgres` + `api1` :8000 + `api2` :8001): 200 concurrent quotes + 200 concurrent redeems across both containers -> exactly 1 winner (3200), 199 losers re-priced (3600, `O1` rejected as `ineligible`), confirm on `api2` + replay on `api1` verified.

## C5 files
NEW `app/engine/index.py` (`RuleIndex`: per-cart sku/category quantities, matching lines, consuming-by-line, per-line max saving, stackable unit matches; eligibility differentially identical to `split_rules`), `app/engine/fast_optimizer.py` (`optimize_fast`, `generate_instances_indexed`; generic indexed DFS for BXGY/bundle + unit-at-a-time search for per-unit rules, admissible bound, dominance pruning, greedy seed), `tests/test_optimizer_fast.py` (325 tests); UPDATED `app/engine/quote.py` (`price_cart` fast by default, `fast=False` = oracle), `app/engine/trace.py` (injectable `optimizer` for `require=` evidence), `app/rulesets.py` (`RuleCatalog` + `CompiledRuleSet.relevant_rules`), README 3b, docs.
Verified: full suite 853 passed with real PostgreSQL (bundled server in sandbox) / 789+64 skipped without; golden pack identical as whole quote dicts; 500-rule catalogue 30-line cart `price_cart` median 2.2 ms / p95 2.4 ms; dense 500-over-60 optimize ~4 ms (full quote ~1.9 s, trace evidence dominates - documented limitation). Mutation check: bound pruning `>=` instead of `>` fails the targeted tie-break test. Docker Compose not re-run in the C5 sandbox (no Docker); owner should re-run it once.

## C6 files
NEW `harness/load_test.py` (open-loop rate-limited load at target RPS across both replicas, achieved RPS + p50/p95/p99, exit 0 only on a real pass, auto cProfile on p95 miss), `harness/check_level2.py` (DoD: mid-load publish consistency, replay 200 cross-replica, 200-way redemption race; exit 0/1), `tests/test_harness_level2.py` (4 tests); UPDATED `harness/_common.py` (500-rule/30-line scenario builders, once-per-30-days scenario, stdlib HTTP client, publish+wait helpers), `harness/README.md`, README (scope, section 3b C6, limitations with measured load numbers), `docs/DESIGN.md` (section 8 Level 2 addendum; PDF not regenerated - no LibreOffice in sandbox), docs.
Verified live (sandbox PostgreSQL + two uvicorn replicas on ports 8000/8001): `check_level2` all 14 checks PASS (798 quotes under mid-load publish, 0 mixed versions; replay 200/200 `match=true` on the other replica; race = 1 winner at 1600, 199 losers re-priced to 2000; winner confirmed cross-replica). `load_test`: 50 RPS -> achieved 50.0, p95 17.2 ms, LOAD OK; 200 RPS target -> achieved ~159-161 RPS, 0 errors, p95 ~330-790 ms on the 2-CPU sandbox (client + replicas share 2 cores) = honest miss, profile shows in-process pricing ~2.3 ms/quote (RuleIndex build ~45%). Owner: re-run `python -m harness.load_test` on the target machine, re-run `docker compose up --build` once, regenerate `docs/DESIGN.pdf` from the updated DESIGN.md if submitting the PDF.

## Perf pass (post-C6)
DONE: prepared per-version rule descriptors (`PreparedRules` on `CompiledRuleSet`), relevance fast path, cached percent->bps, O(1) bounds + child pruning in the per-unit search, no JSON round-trip on quote store; new `tests/test_prepared_rules.py` (92 tests). Full suite 949 passed with PostgreSQL / 885+64 without; determinism + sums OK; DoD OK. Sandbox load: sequential POST /quotes 8.07 -> 5.57 ms; final `load_test` runs LOAD OK (199.6-199.9 RPS, p95 48.6/49.7 ms, 0 errors); p95 fluctuated 37.8-77 ms across runs with sandbox host load. Files: `app/engine/index.py`, `app/engine/fast_optimizer.py`, `app/engine/evaluate.py`, `app/engine/money.py`, `app/engine/quote.py`, `app/engine/trace.py`, `app/quotes.py`, `app/rulesets.py`, `tests/test_prepared_rules.py`, docs. Owner: re-run `harness.load_test` on the Docker machine vs the 172.9 RPS / p95 441.7 ms baseline.

## Exact next steps (owner / submission)
1. On the target machine: `docker compose up --build`, then `python -m harness.check_level2` and `python -m harness.load_test` (200 RPS) against the compose replicas; record the p95 result.
2. Regenerate `docs/DESIGN.pdf` from `docs/DESIGN.md` (now includes the Level 2 addendum) if the PDF is part of the submission; check it stays within 2 pages.
3. Rename the final ZIP to `FullName_P3.zip` and email to hr.india@aptos.com before **28 Nov 2026, 11:00 PM IST**.
4. Optional hardening (out of scope here): horizontal scale-out measurement, Level 3 (simulation, property-based tests).
