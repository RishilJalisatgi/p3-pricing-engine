# Setup Guide (Windows 10/11, PowerShell)

Run every command in **Windows PowerShell** (not cmd). After installing anything, **close and reopen PowerShell** so PATH refreshes.

## 1. What to install

| Software | Needed? | Why |
|---|---|---|
| Python 3.12+ | **MANDATORY** | Run the app and tests locally |
| Git | **MANDATORY** | Assessment requires GitHub commits at least every 2 hours |
| Docker Desktop | **MANDATORY for the Docker deliverable** (`docker compose up --build`); optional if you only run locally | Containerised run |
| VS Code | Optional | Editor |
| Postman / curl | Optional | Swagger UI at `/docs` is enough |

Install (winget ships with Windows 10 21H2+ / 11):
```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Git.Git
winget install -e --id Docker.DockerDesktop     # restart Windows if asked
winget install -e --id Microsoft.VisualStudioCode   # optional
```
Verify (after reopening PowerShell):
```powershell
py --version
git --version
docker --version
docker compose version
```
Python can also be installed from python.org: tick **"Add python.exe to PATH"**.

## 2. Get the project
```powershell
cd $HOME
Expand-Archive .\Downloads\P3_stage_00.zip -DestinationPath .\p3
cd .\p3\P3_promotion_engine
git init
git add .
git commit -m "chore: stage 00 foundation"
```
(First time only: `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"`.)

## 3. Python environment and dependencies
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```
If activation is blocked ("running scripts is disabled"):
```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

## 4. Run locally
```powershell
uvicorn app.main:app --reload --port 8000
```
Open Swagger UI: <http://localhost:8000/docs>. Health: <http://localhost:8000/health>.
Quick check from a second PowerShell window:
```powershell
Invoke-RestMethod http://localhost:8000/health
```
Stop with `Ctrl+C`.

## 4b. Try the API from PowerShell
With the server running (section 4 or 6):
```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/quote -ContentType "application/json" `
  -Body (Get-Content docs\examples\01_greedy_is_wrong.request.json -Raw) | ConvertTo-Json -Depth 10
```
Expected: `final_total` = 3400. (Use `curl.exe`, not `curl`, in PowerShell.)

## 5. Run tests
```powershell
python -m pytest -q
python -m harness.check_determinism
python -m harness.check_sums
```
Expected: all tests pass; both harness scripts print OK (the count grows each stage; see docs/IMPLEMENTATION_STATUS.md).

## 6. Docker Desktop and Docker Compose
1. Start **Docker Desktop** and wait until it says "Engine running".
2. First launch may ask to enable **WSL 2**; accept, then restart if prompted.
```powershell
docker compose up --build
```
Open <http://localhost:8000/docs>. Stop: `Ctrl+C`, then `docker compose down`.
Detached mode: `docker compose up --build -d`; logs: `docker compose logs -f`.

## 7. Common errors and fixes

| Error | Fix |
|---|---|
| `py` / `python` / `git` / `docker` not recognized | Reopen PowerShell; if still failing, reinstall and tick "Add to PATH" |
| `python` opens Microsoft Store | Settings > Apps > Advanced app settings > App execution aliases: turn off the python.exe aliases; use `py` |
| `Activate.ps1 cannot be loaded ... disabled` | `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` |
| `ModuleNotFoundError: app` or `fastapi` | Run from the project root (folder with `pytest.ini`) with the venv activated (`(.venv)` in prompt) |
| `Address already in use` / port 8000 busy | `netstat -ano \| findstr :8000` then `taskkill /PID <pid> /F`, or use `--port 8001` (for Docker change `"8000:8000"` to `"8001:8000"` in `docker-compose.yml`) |
| `error during connect ... docker_engine` / `Cannot connect to the Docker daemon` | Docker Desktop is not running; start it and wait for "Engine running" |
| Docker says WSL 2 / virtualization is disabled | Enable virtualization (VT-x/SVM) in BIOS; run `wsl --install` in an admin PowerShell and restart |
| `docker compose` not found | Update Docker Desktop (Compose v2 is bundled); do not use old `docker-compose` |
| pip SSL / proxy errors | Use a different network or set `HTTPS_PROXY`; retry `pip install -r requirements-dev.txt` |
| Git: `Author identity unknown` | Set `user.name` and `user.email` (section 2) |
| `git push` rejected / auth | Create an empty GitHub repo, then `git remote add origin <url>`, `git branch -M main`, `git push -u origin main` (sign in via the browser prompt) |

> Status: these steps were written for Windows but **not executed on Windows** by the author of this document; Docker steps are **untested** in Stage 00.
