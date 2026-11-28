"""L2-C3: POST /quotes, GET /quotes/{id}, GET /quotes/{id}/replay."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

RULE_X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
RULE_Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
RULE_Z = {"id": "Z", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}
CART = {"priced_at": "2026-11-28T10:00:00Z",
        "lines": [{"sku": "shirt", "unit_price": 2000, "qty": 2}, {"sku": "cap", "unit_price": 1000}]}


@pytest.fixture
def client(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    monkeypatch.setenv("ACTIVE_POLL_MS", "50")
    with TestClient(app) as c:
        yield c


@pytest.mark.postgres
def test_quote_before_any_publish_is_409(client):
    r = client.post("/quotes", json={"cart": CART})
    assert r.status_code == 409 and r.json()["error"] == "conflict" and "published" in r.json()["message"]


@pytest.mark.postgres
def test_create_get_and_replay_over_http(client):
    client.post("/rule-sets", json={"rules": [RULE_X, RULE_Y]})
    c = client.post("/quotes", json={"cart": CART})
    assert c.status_code == 201
    q = c.json()
    assert q["final_total"] == 3400 and q["rule_set_version"] == 1 and q["version"] == 1
    assert q["applied"][0]["rule"] == "Y" and {r["rule"] for r in q["rejected"]} == {"X"}
    uuid.UUID(q["quote_id"])

    g = client.get(f"/quotes/{q['quote_id']}")
    assert g.status_code == 200 and g.json() == q                      # stored exactly as returned

    client.post("/rule-sets", json={"rules": [RULE_Z]})                # marketing publishes v2
    new = client.post("/quotes", json={"cart": CART}).json()
    assert new["rule_set_version"] == 2 and new["final_total"] == 4600
    rep = client.get(f"/quotes/{q['quote_id']}/replay").json()
    assert rep["match"] is True and rep["rule_set_version"] == 1
    assert rep["replayed"]["final_total"] == 3400 and rep["replayed"]["applied"] == q["applied"]
    assert rep["stored_checksum"] == rep["replayed_checksum"]


@pytest.mark.postgres
def test_unknown_or_malformed_quote_ids(client):
    for path in ("", "/replay"):
        r = client.get(f"/quotes/{uuid.uuid4()}{path}")
        assert r.status_code == 404 and r.json()["error"] == "not_found"
        assert client.get(f"/quotes/not-a-uuid{path}").status_code == 422


@pytest.mark.postgres
def test_invalid_cart_is_422_and_nothing_is_stored(client):
    client.post("/rule-sets", json={"rules": [RULE_Y]})
    bad = {"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "a", "unit_price": -5}]}}
    r = client.post("/quotes", json=bad)
    assert r.status_code == 422 and r.json()["error"] == "validation_failed"
    assert client.post("/quotes", json={"cart": CART, "rules": []}).status_code == 422     # rules are not accepted here
    with app.state.db.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM quotes").fetchone()["n"] == 0


@pytest.mark.postgres
def test_search_cap_is_stored_and_replayed(client):
    client.post("/rule-sets", json={"rules": [RULE_X, RULE_Y]})
    q = client.post("/quotes", json={"cart": CART, "max_evaluations": 1}).json()
    assert q["optimal"] is False
    assert client.get(f"/quotes/{q['quote_id']}/replay").json()["match"] is True


@pytest.mark.postgres
def test_database_outage_is_503_but_active_rule_set_still_served(client):
    client.post("/rule-sets", json={"rules": [RULE_Y]})
    qid = client.post("/quotes", json={"cart": CART}).json()["quote_id"]
    app.state.db._pool.close()                                        # database goes away
    try:
        for r in (client.post("/quotes", json={"cart": CART}), client.get(f"/quotes/{qid}"),
                  client.get(f"/quotes/{qid}/replay")):
            assert r.status_code == 503 and r.json()["error"] == "unavailable"
        assert client.get("/rule-sets/active").status_code == 200     # cache needs no DB
    finally:
        app.state.db = None


def test_quote_endpoints_are_503_without_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as c:
        for r in (c.post("/quotes", json={"cart": CART}), c.get(f"/quotes/{uuid.uuid4()}"),
                  c.get(f"/quotes/{uuid.uuid4()}/replay")):
            assert r.status_code == 503 and r.json()["error"] == "unavailable"
        assert c.post("/quote", json={"cart": CART, "rules": [RULE_Y]}).json()["final_total"] == 3400   # Level 1 intact


@pytest.mark.postgres
def test_openapi_documents_the_new_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/quotes", "/quotes/{quote_id}", "/quotes/{quote_id}/replay", "/quote"} <= set(paths)


@pytest.mark.postgres
def test_stored_quote_response_bytes_are_canonical(client):
    """POST/GET /quotes return the response model serialised in one pass (hot path);
    the raw bytes must be exactly StoredQuoteResponse.model_dump_json(exclude_none=True):
    model field order (NOT the scrambled JSONB key order of the stored result), Z-suffixed
    timestamps, and POST bytes == GET bytes for the same quote."""
    from app.schemas import StoredQuoteResponse
    client.post("/rule-sets", json={"rules": [RULE_X, RULE_Y]})
    c = client.post("/quotes", json={"cart": CART})
    assert c.status_code == 201
    canonical = StoredQuoteResponse.model_validate(c.json()).model_dump_json(exclude_none=True)
    assert c.content.decode() == canonical
    assert c.content.startswith(b'{"version":') and b'"created_at":"' in c.content
    g = client.get(f"/quotes/{c.json()['quote_id']}")
    assert g.status_code == 200 and g.content == c.content
