"""L2-C2: publish/read endpoints."""
import pytest
from fastapi.testclient import TestClient

from app.engine.rules import parse_rules
from app.main import app

R10 = {"id": "R10", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}
R20 = {"id": "R20", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 20}


@pytest.fixture
def client(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    monkeypatch.setenv("ACTIVE_POLL_MS", "50")
    with TestClient(app) as c:
        yield c


@pytest.mark.postgres
def test_nothing_published_yet(client):
    r = client.get("/rule-sets/active")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


@pytest.mark.postgres
def test_publish_then_read_active_and_by_version(client):
    p = client.post("/rule-sets", json={"rules": [R10], "note": "launch"})
    assert p.status_code == 201
    body = p.json()
    assert body["version"] == 1 and body["rule_count"] == 1 and len(body["checksum"]) == 64

    a = client.get("/rule-sets/active").json()
    assert a["version"] == 1 and a["note"] == "launch" and a["checksum"] == body["checksum"]
    assert a["rules"][0]["id"] == "R10" and a["rules"][0]["percent"] == "10"

    v2 = client.post("/rule-sets", json={"rules": [R10, R20]}).json()
    assert v2["version"] == 2 and v2["rule_count"] == 2
    assert client.get("/rule-sets/active").json()["version"] == 2       # publisher sees it immediately
    old = client.get("/rule-sets/1").json()
    assert old["version"] == 1 and old["rule_count"] == 1               # history is immutable
    assert client.get("/rule-sets/2").json()["checksum"] == v2["checksum"]


@pytest.mark.postgres
def test_unknown_version_is_404_and_bad_version_is_422(client):
    assert client.get("/rule-sets/7").status_code == 404
    assert client.get("/rule-sets/abc").status_code == 422


@pytest.mark.postgres
@pytest.mark.parametrize("body", [
    {"rules": [{"id": "X", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 0}]},   # bad percent
    {"rules": [{"id": "X", "type": "nope"}]},                                                          # unknown type
    {"rules": [R10, R10]},                                                                             # duplicate ids
    {"rules": [R10], "surprise": 1},                                                                   # extra field
    {"note": "no rules"},                                                                              # missing rules
])
def test_invalid_publish_is_rejected_and_stores_nothing(client, body):
    client.post("/rule-sets", json={"rules": [R10]})                    # v1 exists
    r = client.post("/rule-sets", json=body)
    assert r.status_code == 422 and r.json()["error"] == "validation_failed"
    assert client.get("/rule-sets/active").json()["version"] == 1        # pointer untouched
    assert client.get("/rule-sets/2").status_code == 404                 # nothing stored
    assert client.post("/rule-sets", json={"rules": [R20]}).json()["version"] == 2   # no gap in numbering


@pytest.mark.postgres
def test_empty_rule_set_can_be_published(client):
    assert client.post("/rule-sets", json={"rules": []}).json()["rule_count"] == 0


@pytest.mark.postgres
def test_level1_quote_endpoint_is_unaffected_by_published_versions(client):
    client.post("/rule-sets", json={"rules": [R20]})
    body = {"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "shirt", "unit_price": 1000}]}, "rules": [R10]}
    assert client.post("/quote", json=body).json()["final_total"] == 900     # request rules, not the active set


def test_rule_set_endpoints_are_503_without_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as c:
        for r in (c.post("/rule-sets", json={"rules": []}), c.get("/rule-sets/active"), c.get("/rule-sets/1")):
            assert r.status_code == 503 and r.json()["error"] == "unavailable"
        assert c.post("/quote", json={"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "a", "unit_price": 5}]}}).status_code == 200


@pytest.mark.postgres
def test_active_read_makes_no_db_call(client, monkeypatch):
    client.post("/rule-sets", json={"rules": [R10]})

    def no_db(*a, **k):
        raise AssertionError("GET /rule-sets/active touched the database")

    monkeypatch.setattr(app.state.db._pool, "connection", no_db)
    assert client.get("/rule-sets/active").status_code == 200
    assert client.get("/rule-sets/1").status_code == 200                 # cached version


@pytest.mark.postgres
def test_publish_on_another_replica_becomes_active_here_within_the_poll_interval(client):
    """A second 'replica' (separate pool + cache on the same database) publishes; this app follows."""
    import time
    from app.db import Database
    from app.rulesets import RuleSetCache, RuleSetStore
    other_db = Database(app.state.db.url, connect_timeout=5)
    other_db.open()
    try:
        client.post("/rule-sets", json={"rules": [R10]})
        RuleSetCache(RuleSetStore(other_db), poll_ms=0).publish(
            parse_rules([R20]))
        deadline = time.time() + 3
        while client.get("/rule-sets/active").json()["version"] != 2 and time.time() < deadline:
            time.sleep(0.02)
        assert client.get("/rule-sets/active").json()["version"] == 2
    finally:
        other_db.close()
