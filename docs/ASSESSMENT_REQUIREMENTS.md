# P3 - Promotion and Pricing Engine: Requirements

Source: *Aptos Interns Hiring 2027 Coding Questions.pdf* (problem P3, pp. 7-8) and *Aptos - Coding Guidelines.pdf*.
Deadline: **28 Nov 2026, 11:00 PM IST**. Final zip: `FullName_P3.zip`, emailed to hr.india@aptos.com.

## Level 1 (IN SCOPE)
PDF Level 1 bullets: (1) all rule types with item-level use and exclusivity, (2) correct on the 40-cart golden pack, (3) explanation trace.

| ID | Requirement |
|----|-------------|
| L1-1 | Rules defined in JSON: percentage or fixed discount on an item or category; Buy X get Y (cheapest eligible Y free); bundle price; order-level spend threshold; Nth visit in a month; once per customer per 30 days |
| L1-2 | A cart unit is consumed by at most one non-stackable promotion; exclusivity groups; priorities |
| L1-3 | Lowest valid total, deterministic, clear tie-breaks (greedy is NOT acceptable) |
| L1-4 | Trace: applied rules + units + savings, rejected rules + reasons, rule-set version field |
| L1-5 | 40 golden carts, incl. >= 8 where greedy is wrong |
| L1-6 | Same cart priced 1,000 times -> identical total and trace |
| L1-7 | Order-level discount spread across lines; line allocations sum exactly (1000 over 3 lines = 333/333/334, largest remainder, ties to last line); partial-return refund = discount - line share |
| L1-8 | Money in integer minor units only |
| L1-9 | Deliverables: design doc (1-2 pages), tests, `docker compose up`, README (run, known limits, next week), `harness/` folder separate from app code |

Worked examples in the PDF (must pass): Greedy-is-wrong ($34 not $40), Exclusivity group, Tie-break, Exact spread, Partial return, Trace shape, Once per 30 days (the *pricing-side* behaviour: caller says a redemption exists -> offer not applied, trace explains).

## Level 2 (OUT OF SCOPE)
Versioned rule sets with atomic publish across replicas; `GET /quotes/{id}/replay`; customer limits safe across replicas (200 concurrent redemptions -> exactly 1); p95 < 50 ms at 200 RPS with 500 rules; mid-load publish test.

## Level 3 (OUT OF SCOPE)
Rule simulation over past orders; property-based tests for the exact-sum spread.

## Reading of the Definition of Done (assumption, stated in README)
Treated as Level 1: 40 golden carts, 1,000-run determinism, exact line sums. Treated as Level 2: mid-load publish/replay, 200 concurrent redemptions, p95 load target.

## Common rules to respect
Own GitHub repo, commit at least every 2 h; Docker images must be open-source; harness in `harness/`; design doc must be own reasoning; AI tools allowed but every line must be explainable in interview.
