# Implementation Guidelines and Technical Decisions

## Workflow
Stages 00-03, each ends with tests, a status update and a cumulative zip `P3_stage_NN.zip`; no stage starts without explicit approval.
Level 1 only. No Postgres/Redis/replicas. Prefer simple and correct over clever.

## Stack
Python 3.12, FastAPI, Pydantic v2, pytest, Docker Compose. Engine (`app/engine`) is pure Python and must not import FastAPI (enforced by a test).

## Decisions / assumptions (to be reflected in the design doc)
1. **Money**: integer minor units everywhere; percentages as basis points: `(amount*bps + 5000)//10000` (half-up). No floats.
2. **Units**: each cart line expands to individual units (`shirt#1`, `shirt#2`); promotions list the units they consume.
3. **Non-stackable** rules consume units exclusively. **Stackable** rules do not consume units, apply after non-stackable ones on remaining unit price, never below 0, and still obey exclusivity groups.
4. **Priority** is a tie-break/canonical order only; it never beats a lower total.
5. **Optimizer**: exact branch-and-bound (skip / apply-candidate per rule), pruning on consumed units, exclusivity groups and an optimistic bound. Explicit node cap; if hit, response says `optimal: false`. Never claim optimality otherwise.
6. **Tie-break**: equal totals -> higher sorted priority vector, then lexicographically lower sorted rule IDs (total order => deterministic).
7. **Order-level rules** evaluate after unit-level promotions on the post-discount subtotal.
8. **Nth visit**: caller supplies `customer.visits_this_month` (including current visit); applies when equal to `n`.
9. **Once per 30 days**: caller supplies `customer.redemptions` (`rule_id -> ISO timestamp`) and `priced_at`; ineligible if a redemption is within 30 days. Quoting never writes state; no cross-replica enforcement (Level 2).
10. **Allocation**: order-level discount spread over eligible lines proportionally to post-item amounts, largest remainder, ties to the last line.
11. **`rule_set_version`**: optional passthrough echoed in the trace; no versioning logic.
12. **Rejection reasons**: `ineligible`, `exclusive_with:<id>`, `unit_already_consumed`, `threshold_not_met`, `worse_total`.

## Stage 00 specifics
- Dependencies pinned in `requirements.txt` / `requirements-dev.txt` to the versions tested here (fastapi 0.165.0, pydantic 2.14.4, uvicorn 0.54.0, pytest 9.2.0, httpx 0.29.0).
- No repository was supplied; project created from scratch.
- Dockerfile copies only `app/` and runtime requirements; tests/docs excluded via `.dockerignore`.

## Stage 01 decisions (implemented)
**Modules** (`app/engine/`): `money.py` (bps math, exact proportional split), `models.py` (Cart/Line/Customer, strict ints), `rules.py` (JSON schema, 7 types, validation), `eligibility.py`, `promotions.py` (candidate generation), `selection.py` (unit usage + exclusivity), `evaluate.py` (prices a given selection).

1. **Rule JSON**: `type` discriminator. `percent` accepts a JSON number with <= 2 decimals (converted to basis points via `Decimal`, never float math); `amount` is an integer in minor units. Exactly one of `percent`/`amount` where a reward exists. Unknown fields, bool/float money, duplicate ids, percent outside (0,100] are rejected.
2. **Units**: units on one line are interchangeable, so candidates are "N units of line L" (`Part`); concrete ids (`shirt#1`) are assigned in `evaluate.py` (lowest free index). Repeated SKUs need distinct `line_id`.
3. **State-dependent generation**: `generate_instances(rule, cart, remaining)` takes the still-free units, so a rule can repeat (e.g. buy 2 get 1 on 6 shirts) without reusing a unit. Stage 02's optimizer calls it at every search node.
4. **percentage/fixed**: one instance per matching line with free units (1 unit each); the optimizer repeats them. Fixed discount is per unit, capped at the unit price.
5. **buy_x_get_y**: free units = the cheapest `get.qty` remaining units in the get pool (ties by line index); buy units = any `buy.qty` other free units in the buy pool (all choices enumerated). A free unit priced 0 yields no instance. Applies repeatedly while units remain.
6. **bundle_price**: all unit combinations that satisfy `items` are enumerated; only instances with saving > 0 are emitted; saving is attributed to the bundle's lines by largest remainder.
7. **order_threshold**: `min_spend` is compared to the subtotal AFTER unit-level discounts (static pre-check uses the undiscounted subtotal; reason `threshold_not_met`). Order-level discounts are applied sequentially on the running total in (-priority, id) order.
8. **nth_visit / once_per_30_days**: eligibility gate + reward. With `target` they act as per-unit rewards (consuming, or stackable); without `target` they are order-level. Once-per-30-days: a redemption exactly `window_days` ago is eligible; a redemption timestamp in the future counts as inside the window. Naive datetimes are treated as UTC. `priced_at` is mandatory (no "now") to keep pricing reproducible.
9. **Stackable** (percentage/fixed/gated with target): consumes nothing, applied after consuming rules on each unit's remaining price, `(-priority, id)` order. `buy_x_get_y` and `bundle_price` cannot be stackable (validation error). `stackable` is ignored for order-level rules (they never consume).
10. **Exclusivity**: a rule may not be selected if a DIFFERENT rule of the same group is already selected (`exclusive_with:<id>`); the same rule may repeat. Applies equally to consuming, stackable and order-level rules.
11. **Reasons so far**: `ineligible` (+detail), `threshold_not_met`, `unit_already_consumed`, `exclusive_with:<id>`, `no_effect`. `worse_total` is added by the optimizer in Stage 02.
12. Allocation of order-level discounts across lines is NOT done yet (Stage 02); only `money.split_proportional` exists and is tested (1000 over 3 equal lines = 333/333/334).

## Stage 02 / C1 decisions (optimizer, implemented)
**Deviation from the Stage 00 plan:** the optimizer is *exhaustive DFS with duplicate-state elimination* (not branch-and-bound with an optimistic bound). Reason: candidate savings are state-dependent (cheapest-free, stackable on remaining price, order thresholds), so a simple admissible bound would be error-prone; correctness was prioritised. Pruning = legality only (consumed units, exclusivity, eligibility). Work is bounded by `max_evaluations` (default 200,000); if hit, `optimal=False` and the best found so far is returned.
1. **Search space**: any sequence of rule applications where each application takes the units the rule would take from the *currently free* units (BXGY: cheapest free get units), plus any exclusivity-legal subset of stackable/order-level rules. Every node (including the empty selection) is a valid pricing.
2. **Duplicate elimination**: signature = sorted multiset of applied instances; permutations are expanded once. Instances are canonically sorted before pricing, so unit ids in traces are deterministic.
3. **Flag subsets** (stackable/order-level) are enumerated at every node, not assumed beneficial, because a stackable discount can drop the subtotal below an order threshold (tested).
4. **Tie-break** (total order): lower total; then higher descending priority vector of applied rules (fewer rules wins on equal prefix); then lower sorted applied rule ids; then lexicographically smaller instance list; then fewer/lower flags.
5. **Verification**: 60 random per-unit carts are checked against an independent brute force written in the test file (assigns each unit a rule); BXGY/bundle/stackable/order interactions are covered by hand-computed tests and will be covered by the golden pack.

## Stage 02 / C2 decisions (trace, implemented)
`app/engine/trace.py::build_trace(cart, rules, result, version=None)` returns a JSON-ready dict: `version, optimal, subtotal, final_discount, final_total, applied[{rule,kind,units,saving}], rejected[{rule,reason,detail?}]` (rejected sorted by rule id; every rule appears exactly once).
- **Reasons**: `ineligible`, `threshold_not_met`, `exclusive_with:<id>`, `worse_total`, `tie_break_lost`, `no_effect`, `no_beneficial_application`, `not_selected_search_limit`.
- **worse_total is evidence-based**: the optimizer is re-run with `require=<rule id>` (only selections that actually apply the rule); if the best such total is higher, the detail reports `best_total_with_rule=N` (plus `units_consumed_by=<ids>` when units are contested). Equal total => `tie_break_lost`.
- **`unit_already_consumed` is NOT a top-level reason**: the PDF's trace example rejects rule X (whose units are consumed by Y) as `worse_total`, so unit contention is reported inside `worse_total`'s detail. `selection.check_instance` still returns `unit_already_consumed` internally.
- If the evaluation cap was hit (`optimal=false`), no `worse_total` is claimed; losers get `not_selected_search_limit`.
- Cost: one extra capped search per rejected eligible rule (acceptable at Level 1).
- `optimize(..., require=...)` was added to optimizer.py (default behaviour unchanged; returns None if no selection can apply the rule).

## Stage 02 / C3 decisions (allocation, implemented)
`app/engine/allocation.py::allocate(cart, priced)` -> `Allocation(per_rule, order_discount, payable, line_discount)`.
1. Each order-level rule's saving is split over lines **in proportion to the line's remaining amount** (line_net minus earlier order rules' shares) with `money.split_proportional`: largest remainder, ties to the last line. 1000 over three 1000-lines = 333/333/334. Lines worth 0 get 0; no line can go negative.
2. `payable[i] = line_net[i] - order share`; a full-line return refunds `payable[i]` (spec example: 1000 - 334 = 666). `line_discount[i]` = item-level + order-level discount; invariants asserted in code and tests: sum(line_discount) = total discount, sum(payable) = final total, sum(order shares) = order discount.
3. Per-unit refunds for partial *quantity* returns within one line are not modelled (out of Level 1 scope as written; the spec example returns a whole line).
4. `app/engine/quote.py::price_cart(cart, rules, version=None)` combines optimize + trace + allocation into one JSON-ready dict (trace fields plus `lines[]` and `order_allocations[]`); Stage 03's `POST /quote` will wrap it.

## Stage 02 / C4-C5 decisions (golden pack, determinism, harness)
- **Golden pack**: 40 carts in `tests/golden/golden_01_20.json` and `golden_21_40.json`; every expected total/applied/rejected value is hand-computed (arithmetic in each cart's `note`). Runner `tests/test_golden.py` checks total, applied ids, exact rejected-id set + reason prefixes, rule partition, money invariants, optional per-line payable, determinism, size == 40, tag coverage.
- **Greedy-failure carts**: 9 (G21-G29, tag `greedy_fails`): PDF example, bundle vs two single discounts, big bundle vs two disjoint bundles, order-level group priority trap, stackable breaking a threshold, item discount breaking a threshold, BXGY vs percentage (x2), bundle vs fixed. `tests/greedy.py` implements two naive greedy pricers (best-immediate-saving, and input-order; both then add every legal stackable/order rule by priority). The tests assert BOTH give a strictly worse total than expected on all 9 carts, and that the optimizer is never worse than either greedy on any of the 40.
- **Tie-break carts**: G30-G33 (priority, id, competition for one unit, different units).
- **Determinism**: `tests/test_determinism.py` prices a rich cart 1,000 times (identical JSON), checks rule input order is irrelevant; `harness/check_determinism.py` and `harness/check_sums.py` are runnable scripts (exit 0/1) - see harness/README.md. They are not a load/concurrency harness (Level 2).
