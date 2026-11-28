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
