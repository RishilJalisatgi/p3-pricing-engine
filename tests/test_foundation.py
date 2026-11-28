"""Stage 00 smoke tests: app boots, health works, docs route exists, engine is FastAPI-free."""
import pathlib

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_ok():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_swagger_ui_served():
    r = client.get("/docs")
    assert r.status_code == 200
    assert "swagger" in r.text.lower()


def test_openapi_lists_health():
    assert "/health" in client.get("/openapi.json").json()["paths"]


def test_unknown_route_404():
    assert client.get("/nope").status_code == 404


def test_engine_package_does_not_import_fastapi():
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "engine"
    for f in root.rglob("*.py"):
        for line in f.read_text().splitlines():
            stripped = line.strip()
            assert not (stripped.startswith(("import fastapi", "from fastapi", "import starlette", "from starlette"))), f
