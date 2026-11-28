"""L2-C4 HTTP endpoints: POST /quotes/{id}/redeem, /confirm, /release."""
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

RULE_O1 = {"id": "O1", "type": "once_per_30_days", "target": {"sku": "shirt"}, "percent": 20}
RULE_P1 = {"id": "P1", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}


def cart_body(customer_id: str = "c1"):
    return {
        "cart": {
            "priced_at": "2026-11-28T10:00:00Z",
            "customer": {"customer_id": customer_id},
            "lines": [{"sku": "shirt", "unit_price": 2000, "qty": 2}],
        }
    }


@pytest.fixture
def client(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    monkeypatch.setenv("ACTIVE_POLL_MS", "50")
    with TestClient(app) as c:
        yield c


@pytest.mark.postgres
def test_redeem_confirm_release_and_ttl_over_http(client):
    client.post("/rule-sets", json={"rules": [RULE_O1, RULE_P1]})
    q1 = client.post("/quotes", json=cart_body()).json()["quote_id"]
    q2 = client.post("/quotes", json=cart_body()).json()["quote_id"]

    r1 = client.post(f"/quotes/{q1}/redeem", json={"ttl_seconds": 60})
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["redeemed"] is True and b1["quote_id"] == q1 and b1["final_total"] == 3200
    assert b1["claimed_rules"] == ["O1"] and b1["lost_rules"] == [] and b1["expires_at"] is not None

    # Second quote loses, gets a new re-priced quote with O1 rejected, and replay matches.
    r2 = client.post(f"/quotes/{q2}/redeem")
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["redeemed"] is False and b2["quote_id"] != q2 and b2["final_total"] == 3600
    assert b2["lost_rules"] == ["O1"] and b2["claimed_rules"] == []
    rej = {x["rule"]: x for x in b2["rejected"]}
    assert rej["O1"]["reason"] == "ineligible" and "already_redeemed_" in rej["O1"]["detail"]
    assert client.get(f"/quotes/{b2['quote_id']}/replay").json()["match"] is True

    # Release q1 -> q2 (original quote) can now redeem cleanly!
    rel = client.post(f"/quotes/{q1}/release")
    assert rel.status_code == 200 and rel.json() == {"quote_id": q1, "status": "released", "rules": ["O1"]}

    r2_retry = client.post(f"/quotes/{q2}/redeem", json={"ttl_seconds": 0.1})
    assert r2_retry.status_code == 200 and r2_retry.json()["redeemed"] is True

    # Wait past TTL -> confirm fails 409, and q1 can redeem & confirm.
    time.sleep(0.18)
    c_expired = client.post(f"/quotes/{q2}/confirm")
    assert c_expired.status_code == 409 and c_expired.json()["error"] == "conflict"

    assert client.post(f"/quotes/{q1}/redeem").json()["redeemed"] is True
    conf = client.post(f"/quotes/{q1}/confirm")
    assert conf.status_code == 200 and conf.json() == {"quote_id": q1, "status": "confirmed", "rules": ["O1"]}


@pytest.mark.postgres
def test_confirm_without_redeem_or_release_after_confirm_is_409_and_unknown_is_404(client):
    client.post("/rule-sets", json={"rules": [RULE_O1]})
    qid = client.post("/quotes", json=cart_body()).json()["quote_id"]

    assert client.post(f"/quotes/{qid}/confirm").status_code == 409
    assert client.post(f"/quotes/{qid}/redeem").json()["redeemed"] is True
    assert client.post(f"/quotes/{qid}/confirm").status_code == 200
    assert client.post(f"/quotes/{qid}/release").status_code == 409

    missing = uuid.uuid4()
    for suffix in ("redeem", "confirm", "release"):
        assert client.post(f"/quotes/{missing}/{suffix}").status_code == 404
        assert client.post(f"/quotes/not-a-uuid/{suffix}").status_code == 422


@pytest.mark.postgres
def test_invalid_redeem_body_is_422(client):
    client.post("/rule-sets", json={"rules": [RULE_O1]})
    qid = client.post("/quotes", json=cart_body()).json()["quote_id"]
    for bad in ({"ttl_seconds": 0}, {"ttl_seconds": -5}, {"ttl_seconds": True}, {"ttl_seconds": "5"}, {"extra": 1}):
        r = client.post(f"/quotes/{qid}/redeem", json=bad)
        assert r.status_code == 422 and r.json()["error"] == "validation_failed"


def test_claim_endpoints_are_503_without_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as c:
        qid = uuid.uuid4()
        for suffix in ("redeem", "confirm", "release"):
            r = c.post(f"/quotes/{qid}/{suffix}")
            assert r.status_code == 503 and r.json()["error"] == "unavailable"


@pytest.mark.postgres
def test_claim_endpoints_are_503_when_db_down(client):
    client.post("/rule-sets", json={"rules": [RULE_O1]})
    qid = client.post("/quotes", json=cart_body()).json()["quote_id"]
    app.state.db._pool.close()
    try:
        for suffix in ("redeem", "confirm", "release"):
            r = client.post(f"/quotes/{qid}/{suffix}")
            assert r.status_code == 503 and r.json()["error"] == "unavailable"
    finally:
        app.state.db = None


@pytest.mark.postgres
def test_openapi_documents_claim_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert {
        "/quotes/{quote_id}/redeem",
        "/quotes/{quote_id}/confirm",
        "/quotes/{quote_id}/release",
    } <= set(paths)
