# P3 Promotion and Pricing Engine - Design (Level 1)

**Hard core, named before coding:** best-price stacking is a combinatorial search in which a greedy choice is provably wrong (e.g. "buy 2 shirts get a cap free" beats nothing locally but loses to "40% off both shirts": 4000 vs 3400). Everything else (JSON rules, trace, exact spread) is built around getting that search exact and deterministic.

## 1. Components
```
 client --POST /quote--> app/main.py + schemas.py   validate (Pydantic), map errors -> 422/500
                              |
                              v      app/engine (pure Python, no web imports)
                         quote.price_cart
        +---------------------+------------------------+
        v                     v                        v
   optimizer.py          trace.py                 allocation.py
   exact search     (why applied/rejected)   (spread order discount)
        |  uses
        +--> eligibility.py  static gates (visit count, 30-day window, items present, threshold)
        +--> promotions.py   candidate applications of each rule type, given still-free units
        +--> selection.py    legality: unit used once, exclusivity group
        +--> evaluate.py     prices a selection (consume -> stackable -> order-level)
   rules.py / models.py / money.py : JSON schema, cart models, integer money + exact split
```
The service is **stateless** (no database, cache or shared mutable state): any replica gives the same answer for the same request.

## 2. Data model
- **Cart**: `lines[{sku, category?, unit_price, qty, line_id?}]`, `priced_at`, `customer?{customer_id, visits_this_month, redemptions{rule_id: last time}}`. Money = integer minor units (strict ints; floats rejected). Units are `line_id#n` (e.g. `shirt#2`); units on a line are interchangeable.
- **Rule** (JSON, discriminated by `type`): `percentage_discount`, `fixed_discount`, `buy_x_get_y`, `bundle_price`, `order_threshold`, `nth_visit`, `once_per_30_days`; common `id, priority, exclusivity_group, stackable`. Percent is parsed with `Decimal` (<= 2 decimals) into basis points; discount = `(amount*bps+5000)//10000`.
- **Instance** = one application of a rule (parts: line, n units, saving). **Selection** = free units per line, group owners, applied instances, chosen stackable/order rules. **Priced**, **Allocation**, trace are immutable results.

## 3. Pricing and optimization algorithm
1. Static eligibility removes rules that cannot apply (reason recorded).
2. **Exhaustive depth-first search** over legal selections. A step applies one candidate of one rule to the *still-free* units (buy-x-get-y frees the cheapest eligible units). Legality = a unit is consumed by at most one non-stackable promotion; a rule may not be selected if a *different* rule of its exclusivity group is. Selections reached through different orders of the same applications are merged (signature = multiset of applications), so each is expanded once.
3. At **every** node all legal subsets of stackable and order-level rules are priced, not assumed beneficial: a stackable 10% can drop the subtotal under a spend threshold and lose a bigger order discount (golden carts G16, G25).
4. Pricing order: consuming promotions -> stackable rules on each unit's remaining price -> order-level rules on the running total in (-priority, id) order; the spend threshold uses the subtotal after unit-level discounts.
5. **Tie-break (total order):** lowest total; higher priorities of applied rules; lower sorted rule ids; canonical (lexicographic) unit list; fewer extra rules.
6. **Order-discount spread:** each order rule's saving is split over lines in proportion to what each line still costs, largest remainder, ties to the last line: 1000 over three 1000-lines = 333/333/334; a full-line refund is that line's `payable` (666 for the 334 line).

**Cost.** Nodes = distinct reachable multisets of applications; work per node = legal flag subsets x O(units + rules). Worst case exponential. Hard cap `max_evaluations` (API default 50,000; measured ~58 us per evaluation; one 12-unit cart with 5 rules needed 380 evaluations, 0.02 s). If the cap is hit the best selection found is returned with `"optimal": false` and the trace never claims `worse_total`. Level 2's p95 target and rule indexing are **not** attempted.

## 4. Correctness and determinism
- No floats anywhere in money; integer arithmetic with documented rounding; line discounts, payables and order allocations are asserted to sum exactly to the totals.
- The result is a pure function of (cart, rules): no clock (`priced_at` is input), no randomness, no dict/set iteration affecting output (all orders sorted), input rule order is irrelevant (tested by permuting).
- Evidence: 40 hand-computed golden carts (9 where two naive greedy pricers give a worse total, 4 tie-break carts); 60 random carts compared with an independent brute force; the same cart priced 1,000 times gives identical JSON; `harness/check_sums.py` over 540 quotes; 458 tests in total.
- Rejections carry evidence: `worse_total` is reported only after re-running the search with that rule forced in and finding a strictly higher best total (`best_total_with_rule=N`).

## 5. Failure modes and handling
| Failure | Handling |
|---|---|
| Malformed JSON, float money, bad rule/percent/date, duplicate rule ids, unknown fields | HTTP 422 `{error, details[{field, message}]}`; nothing is priced |
| Search too large | evaluation cap -> `optimal:false`, honest trace reason `not_selected_search_limit` |
| Unexpected exception | HTTP 500 generic body, details logged, no stack trace to client |
| Caller sends wrong visit count or redemption history | engine trusts caller data (documented); result is only as right as the input |
| Two branches quote the same customer simultaneously | both quotes may include a once-per-30-days offer: Level 1 quoting reserves nothing |
| Order abandoned after quoting | nothing was reserved, so nothing leaks; the hard-core question "where is the claim reserved?" is answered only for Level 2 (below) |
| Process crash / restart | stateless; the caller retries |

## 6. Assumptions
Full list in `docs/IMPLEMENTATION_GUIDELINES.md`. Key ones: priority is only a tie-break; `buy_x_get_y`/`bundle_price` cannot be stackable; order-level rules never consume units; naive timestamps are UTC; a redemption exactly 30 days old is eligible, a future-dated one counts as inside the window; the DoD items for publish-under-load, 200 concurrent redemptions and p95 are read as Level 2.

## 7. Deliberately left out (and the risk that remains)
Level 3 only: rule simulation; property-based tests; partial-quantity refunds within a line. (Level 2 items originally listed here are implemented - see section 8.)

## 8. Level 2 addendum (implemented after the Level 1 design above)
- **Store**: PostgreSQL 16 is the only shared state; replicas are stateless. Rule-set versions are immutable rows; publish = insert + move the singleton active pointer in one transaction under an advisory lock. Replicas cache compiled versions and poll only the pointer (`ACTIVE_POLL_MS`), so pricing never waits on the DB for rules; a quote records the version it actually used, and replay re-prices the stored cart under the stored version (byte-compared).
- **Claims**: once-per-30-days is reserved at redeem time with one atomic `INSERT ... ON CONFLICT ... DO UPDATE ... WHERE <previous claim free/expired> RETURNING` per (customer, rule), DB clock as the time source, TTL for abandoned reservations; losers are re-priced without the offer. Verified: 200 concurrent redeems across two replicas -> exactly 1 winner (`harness/check_level2.py`, all 14 checks pass).
- **Speed**: rules are indexed by sku/category (`RuleIndex`, `RuleCatalog`); the fast exact optimizer returns the Level 1 oracle's result (differentially tested, 325 tests) at ~2.3 ms per 500-rule/30-line quote in-process. End-to-end on a 2-CPU sandbox (load generator + both replicas on the same 2 cores): 50 RPS with p95 17 ms; 200 RPS target saturates the sandbox at ~160 RPS with p95 ~0.6 s - the bottleneck is per-request framework/IO CPU, not pricing (profile in IMPLEMENTATION_STATUS.md). Re-measure on the target machine with `python -m harness.load_test`.
