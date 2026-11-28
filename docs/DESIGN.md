# P3 Promotion and Pricing Engine - Design

Repository (full commit history is in it, and in the `.git` folder of the submitted zip): https://github.com/RishilJalisatgi/p3-pricing-engine

**Hard core, named before coding.** Best-price stacking is a combinatorial search in which greedy is provably wrong: "buy 2 shirts, get a cap free" looks best locally but loses to "40% off both shirts" (total 4,000 vs 3,400). Three problems sit around it: pricing must not wait on the database, a once-per-30-days claim must be reserved atomically across replicas, and a discount must be split across lines without losing a cent. The design is built around these four.

## 1. Components
```
 client --> replica 1 | replica 2     identical stateless FastAPI workers (WEB_CONCURRENCY=2 each)
              main.py, schemas.py     validation, error envelope
              quotes / claims / rulesets / simulation / orders     service layer
              in-memory per worker: compiled rule-set cache + prepared rule index (no DB on the pricing path)
              engine/ (pure Python, no web imports)
                index.py + fast_optimizer.py   exact search      optimizer.py = Level 1 oracle
                promotions / selection / evaluate / eligibility
                trace.py (why applied/rejected)  allocation.py + money.py (exact spread)  simulate.py
                         |
                         v
              PostgreSQL 16 = the only shared state: rule_sets, active_rule_set, quotes, offer_claims
```
`docker compose up` starts PostgreSQL and two replicas (:8000, :8001). Migrations run at startup under a lock, so both replicas can start together.

## 2. Data model
- **rule_sets(version PK, rules JSONB, checksum)**: immutable, append-only. **active_rule_set**: singleton pointer to one version.
- **quotes(id, rule_set_version FK, cart JSONB, result JSONB, final_total, created_at)**: written once, never updated, so replay always has the exact inputs. BRIN index on `created_at` (rows arrive in time order; a B-tree would slow the hot INSERT).
- **offer_claims(customer_id, rule_id PK; status reserved|confirmed|released; claimed_at; expires_at; quote_id FK)**.
- **Cart:** `lines[{sku, category?, unit_price, qty, line_id?}]`, `priced_at`, optional `customer{customer_id, visits_this_month, redemptions}`. Money is integer minor units (floats rejected). Units are `line_id#n`; units on a line are interchangeable. Percent is parsed with `Decimal` into basis points; discount = `(amount*bps + 5000) // 10000`.

## 3. Algorithm: exact, deterministic, fast
1. **Eligibility and index.** Static gates remove rules that cannot apply (reason recorded). A rule index by SKU/category means only relevant rules are evaluated; per-version descriptors are prepared once, not per request.
2. **Search.** Depth-first over legal selections. A step applies one candidate of one rule to the still-free units (buy-x-get-y frees the cheapest eligible units). Legal = each unit used by at most one non-stackable promotion; one rule per exclusivity group. Orders that reach the same multiset of applications are merged.
3. **Pruning that keeps it exact.** An admissible upper bound on remaining savings prunes a branch only when it is strictly worse (pruning on "equal" would drop tie-break winners; a mutation test proves it). Dominance pruning applies to rules with the same lines/priority/group and larger-or-equal discounts, and is disabled when a spend-threshold rule exists. The Level 1 exhaustive optimizer stays as an oracle; 325 differential tests (40 golden carts, random carts of every rule type, every re-search, 500-rule carts) require identical results.
4. **Stackable and order-level rules** are priced as every legal subset at every node, not assumed beneficial: a stackable 10% can push the subtotal under a spend threshold and lose a bigger order discount.
5. **Pricing order:** consuming promotions, then stackable rules per unit, then order-level rules on the running total in (-priority, id) order.
6. **Tie-break (total order):** lowest total; higher priorities; lower sorted rule ids; canonical unit list; fewer extra rules. No clock, randomness or unordered iteration affects output: the same cart priced 1,000 times gives identical JSON.
7. **Cost.** Worst case is exponential in distinct application sets. `max_evaluations` (default 50,000, ~58 us each) caps work; if hit, the best found is returned with `"optimal": false` and the trace never claims `worse_total`. A 500-rule catalogue with a 30-line cart prices in ~1.3-2 ms in-process; end-to-end service time is ~4 ms.
8. **Exact spread.** Each order-level saving is split across lines in proportion to what each line still costs, largest remainder, ties to the last line (1,000 over three equal lines = 333/333/334). Sums are asserted exact. A full-line refund is that line's `payable` (666 for the 334 line). Hypothesis tests check exact sum, no negative part and refund correctness on random carts.

## 4. Consistency model
- **Publish: atomic.** The new version and the active pointer change in one transaction under a PostgreSQL advisory lock. Workers poll only the pointer (`ACTIVE_POLL_MS`, 200 ms) and cache compiled versions. Trade-off: for up to one poll interval a worker may price with the previous version. That is safe because **a quote is priced entirely under one version and records it** (verified: 0 mixed-version quotes under mid-load publish).
- **Replay.** `GET /quotes/{id}/replay` re-prices the stored cart under the stored version and compares bytes. Pricing is a pure function of (cart, rules), so it must match.
- **Once per 30 days: reserved at `/redeem`, not at quote time.** Quoting stays read-only. Redeem runs one atomic `INSERT ... ON CONFLICT (customer, rule) DO UPDATE ... WHERE <previous claim free or expired> RETURNING`. Row locking serialises concurrent claimers of the same (customer, rule) across replicas with no global lock; other customers never wait. Times come from the database clock, so replica clock skew cannot matter. The loser is re-priced without the offer and the trace explains why. `confirm` locks the claim for the window; `release` frees it early.
- **Abandoned order.** A reservation expires after `CLAIM_TTL_SECONDS` (300). Expired reserved rows are claimable by the same WHERE clause and ignored by history reads, so no sweeper is needed and nothing leaks.
- **Simulation.** A pure function of (stored quotes in a half-open time window, draft rules). The baseline is the stored result, so the active rules give a zero delta. It is read-only by construction (one SELECT); tests snapshot quotes, rule sets, the active pointer and claims before and after.
- **Durability.** Quote inserts commit with full durability by default. `QUOTE_SYNC_COMMIT=off` skips only the WAL fsync wait for them; claims and rule sets are always fully durable.

## 5. Failure modes and how each is handled
| Failure | Handling |
|---|---|
| Malformed JSON, float money, bad rule/percent/date, duplicate rule ids, unknown fields | 422 with `{error, details[{field, message}]}`; nothing priced or stored |
| Search too large | Evaluation cap, `optimal:false`, trace reason `not_selected_search_limit` |
| Two branches redeem one customer's offer in the same second | Exactly one upsert wins; the other order is re-priced without the offer (200 concurrent redeems over two replicas, 1 winner) |
| Replica killed mid-request | Tested: `docker kill` of one replica during `check_level2` load; the other replica kept serving and all invariants held. By design a quote is one transaction and a claim is one statement, so nothing half-done persists; the client retries on the other replica; a killed claimer's reservation expires by TTL |
| PostgreSQL down | `/ready` fails, DB endpoints return 503; `POST /quote` (rules in the request) still works |
| Concurrent publishes | Advisory lock serialises them (40 concurrent publishes over two replicas gave 40 gap-free versions) |
| Stale version on a worker after publish | Bounded by one poll interval; recorded on the quote; replay exact |
| Simulation overloads CPU | Capped at 20,000 orders, one at a time per worker, 429 + `Retry-After` |
| Wrong visit count or redemption history from the caller | Engine trusts it (documented); the result is only as right as the input |
| Unexpected exception | Generic 500 body, details logged, no stack trace to the client |

## 6. Deliberately left out, and the risk that remains
- **Partial-quantity refunds within a line.** Risk: a partial return needs manual math.
- **Simulation on a separate replica or queue.** Risk: it shares CPU with live quoting; mitigated by caps and the gate, not removed.
- **Nth-visit counting inside the engine.** Risk: trusts the caller's count.
- **Rule-set rollback endpoint.** Republish old rules as a new version; risk: one extra step in an incident.
- **Authentication and rate limiting.** Risk: anyone who can reach the API can publish.
- **Optimizer-vs-brute-force property tests on random rule sets.** Covered by 60 random brute-force carts and 325 differential tests; risk: a rule mix the generators never produce.

## 7. Evidence
1,145 tests (PostgreSQL 16); 40 hand-computed golden carts (9 where two naive greedy pricers lose); determinism x 1,000; exact sums over 540 quotes; `check_level2` 14/14 (mid-load publish, replay 200/200, 200-way redeem gives 1 winner); `check_simulation` OK. At 200 RPS with 500 rules over two replicas, run inside the compose network: **p95 36.4 ms, 0 errors**. From a Windows host through Docker Desktop's port proxy the same run reads 52-88 ms (proxy overhead, not application time). Scaling is replicas x workers; keep workers x replicas x `DB_POOL_MAX` under PostgreSQL `max_connections` (40 of 100 as shipped).
