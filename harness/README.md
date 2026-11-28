# harness/

Kept separate from application code (assessment rule). Run from the project root with the venv active:

```powershell
python -m harness.check_determinism            # G21, G35, G40 priced 1,000 times each; total AND trace must be identical
python -m harness.check_determinism --all --runs 100
python -m harness.check_sums                   # line discounts sum exactly (40 golden carts + 500 seeded random carts)
python -m harness.check_sums --random 2000 --seed 7
```
Both exit with code 0 on success and 1 on any violation. Not in scope for Level 1: load script / p95 (Level 2), concurrency and replica harnesses.
