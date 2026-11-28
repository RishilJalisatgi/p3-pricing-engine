# Aptos P3 - Promotion and Pricing Engine (Level 1)

**Status: Stage 01.** Rule schema, all 7 promotion types, eligibility, unit usage and exclusivity are implemented and tested. The best-price optimizer, traces and `POST /quote` come in Stages 02-03; for now only `GET /health` and Swagger UI exist. See `docs/IMPLEMENTATION_STATUS.md`.

## Purpose
Price a cart with the lowest valid total using JSON-defined promotions, with exclusivity, deterministic tie-breaks and an explanation trace. Scope: Level 1 only (see `docs/ASSESSMENT_REQUIREMENTS.md`).

## Prerequisites (Windows PowerShell)
| Software | Needed? |
|---|---|
| Python 3.12+ | **Mandatory** |
| Git | **Mandatory** (commit history is assessed) |
| Docker Desktop | **Mandatory** for `docker compose up --build`; optional for local-only runs |
| VS Code, Postman | Optional |

Full step-by-step guide with troubleshooting: **`docs/SETUP_GUIDE.md`**.

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Git.Git
winget install -e --id Docker.DockerDesktop
# close and reopen PowerShell, then:
py --version; git --version; docker --version
```

## Install and run locally
From the project folder (the one containing `pytest.ini`):
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```
- Swagger UI: http://localhost:8000/docs
- Health: http://localhost:8000/health

## Run tests
```powershell
python -m pytest -q
```

## Docker Compose
Start Docker Desktop (wait for "Engine running"), then:
```powershell
docker compose up --build
```
Open http://localhost:8000/docs. Stop with `Ctrl+C` and `docker compose down`.
*Not yet verified by the author (no Docker in the build environment).*

## Project layout
```
app/main.py        FastAPI app (health only in Stage 00)
app/engine/        pure-Python pricing engine (money, models, rules, eligibility, promotions, selection, evaluate); must not import FastAPI
tests/             pytest suite
harness/           determinism / invariant checkers (later stages)
docs/              requirements, guidelines, status, setup guide
Dockerfile, docker-compose.yml, requirements*.txt
```

## API usage
Only `GET /health` exists now. `POST /quote` with examples arrives in Stage 03.

## Architecture overview, known limitations, next steps
Planned architecture and decisions: `docs/IMPLEMENTATION_GUIDELINES.md`. This README will be completed in Stage 03 (architecture, limitations, "what I would do with another week", design document).

Current limitations: no optimizer / quote endpoint yet; Docker untested; Level 2/3 features deliberately excluded.
