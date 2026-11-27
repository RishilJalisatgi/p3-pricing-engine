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
