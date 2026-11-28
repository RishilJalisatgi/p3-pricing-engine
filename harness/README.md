# harness/

Kept separate from application code (assessment rule). Run from the project root with the venv active:

```powershell
python -m harness.check_determinism            # G21, G35, G40 priced 1,000 times each; total AND trace must be identical
python -m harness.check_determinism --all --runs 100
python -m harness.check_sums                   # line discounts sum exactly (40 golden carts + 500 seeded random carts)
python -m harness.check_sums --random 2000 --seed 7
```
Both exit with code 0 on success and 1 on any violation.

Level 2 (L2-C6; need two running replicas sharing PostgreSQL, e.g. `docker compose up`):

```powershell
python -m harness.check_level2                 # DoD: mid-load publish (no mixed versions), replay of 200 quotes on the other replica, 200 concurrent redeems -> exactly 1 winner
python -m harness.load_test                    # publishes a 500-rule catalogue, drives POST /quotes at 200 RPS for 20s across both replicas, reports achieved RPS + p50/p95/p99
python -m harness.load_test --rps 50 --duration 10
python -m harness.load_test --profile          # cProfile of one in-process quote (where pricing time goes)
```

`check_level2` prints PASS/FAIL per check and exits 0 only if all pass. `load_test` exits 0 only with no errors, >= 95% of the target rate achieved and p95 < 50 ms; otherwise it prints the honest numbers (and profiles if p95 missed).
