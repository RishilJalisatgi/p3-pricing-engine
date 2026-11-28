# harness/

Load, invariant and DoD checkers, kept apart from application code. Run from the project root with the venv active. Every script exits 0 on success and 1 on any violation.

## Offline checks (no server needed)
```powershell
python -m harness.check_determinism                 # G21, G35, G40 priced 1,000 times each: total AND trace identical
python -m harness.check_determinism --all --runs 100
python -m harness.check_sums                        # line discounts sum exactly (40 golden + 500 seeded random carts)
python -m harness.check_sums --random 2000 --seed 7
```

## Live checks (need both replicas: `docker compose up --build`)
```powershell
python -m harness.check_level2      # 14 checks: mid-load publish (no quote mixes versions), replay of 200 quotes on the
                                    # OTHER replica, 200 concurrent redeems -> exactly 1 winner, losers re-priced
python -m harness.check_simulation  # POST /simulations; run with NO other quote traffic
python -m harness.load_test         # publishes a 500-rule catalogue, POST /quotes at 200 RPS for 20 s over both replicas
python -m harness.load_test --rps 50 --duration 10
python -m harness.load_test --profile               # cProfile of one in-process quote
```
- `load_test` exits 0 only with no errors, at least 95% of the target rate achieved and p95 < 50 ms; otherwise it prints the numbers and a profile. Results depend on the CPU count and the path to the replicas: the load generator, both replicas and PostgreSQL compete for cores on one machine, and from a Windows host the Docker Desktop port proxy adds latency. For a clean p95, run it from inside the compose network.
- `HARNESS_KEEP_ALIVE=1` reuses HTTP connections (default is a fresh connection per request, which measured better through Docker Desktop's proxy).
- `check_simulation` publishes one baseline version, creates 60 stored quotes, then verifies: the active rules (as `base_version` and as an inline copy carrying the version's checksum) give `total_delta == 0`; two modified drafts (25% instead of 10%, and no promotions) match an **independent integer calculation inside the harness** (totals, per-order totals, rule-usage change, top-N ranking) and are identical on both replicas; the active version and checksum are unchanged and no new version appears; a once-per-30-days offer simulated 4 times can still be redeemed afterwards; invalid input gives 422 in the error envelope and an unknown version gives 404.
- Do not run simulations during `load_test` if you want clean latency numbers.

`tests/test_harness_level2.py` and `tests/test_harness_simulation.py` test the harness itself against in-process fakes: each must pass on a correct fake and fail on a wrong total, a simulation that publishes, or one that burns a claim.