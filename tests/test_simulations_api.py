"""L3-C5: POST /simulations over HTTP (real PostgreSQL, quotes created through the real API)."""
import inspect
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.main import app

T0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
RULE_Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
RULE_P = {"id": "P", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100}
RULE_Z = {"id": "Z", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}
CARTS = {
    "A": [{"sku": "shirt", "unit_price": 2000, "qty": 2}, {"sku": "cap", "unit_price": 1000}],
    "B": [{"sku": "cap", "unit_price": 1000}],
    "C": [{"sku": "shirt", "unit_price": 2000}],
}


def iso(dt):
    return dt.isoformat()


@pytest.fixture
def client(fresh_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    monkeypatch.setenv("ACTIVE_POLL_MS", "50")
    with TestClient(app) as c:
        yield c


@pytest.fixture
def world(client):
    """v1 = [Y, P]; quotes A, B, C created over HTTP, then dated T0, T0+1h, T0+2h."""
    assert client.post("/rule-sets", json={"rules": [RULE_Y, RULE_P]}).status_code == 201
    ids = {}
    for hours, name in enumerate("ABC"):
        r = client.post("/quotes", json={"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": CARTS[name]}})
        assert r.status_code == 201
        ids[name] = r.json()["quote_id"]
        with app.state.db.connection() as conn:
            conn.execute("UPDATE quotes SET created_at = %s WHERE id = %s", (T0 + timedelta(hours=hours), ids[name]))
    return ids


def sim(client, **body):
    body.setdefault("since", iso(T0))
    return client.post("/simulations", json=body)


def snapshot():
    with app.state.db.connection() as conn:
        q = conn.execute("SELECT count(*) AS n, md5(string_agg(t::text, '|' ORDER BY id)) AS h FROM quotes t").fetchone()
        rs = conn.execute("SELECT count(*) AS n, md5(string_agg(t::text, '|' ORDER BY version)) AS h FROM rule_sets t").fetchone()
        ptr = conn.execute("SELECT version, activated_at FROM active_rule_set WHERE id = 1").fetchone()
        cl = conn.execute("SELECT count(*) AS n FROM offer_claims").fetchone()
    return (q["n"], q["h"], rs["n"], rs["h"], ptr["version"], ptr["activated_at"], cl["n"])


# ------------------------------------------------------------------ happy paths
@pytest.mark.postgres
def test_inline_draft_summary_deltas_and_most_affected_orders(client, world):
    r = sim(client, draft_rules=[RULE_Z])
    assert r.status_code == 200
    b = r.json()
    s = b["summary"]
    assert (s["orders"], s["orders_changed"], s["orders_cheaper"], s["orders_costlier"]) == (3, 3, 2, 1)
    assert (s["baseline_total"], s["draft_total"], s["total_delta"]) == (5400, 5000, -400)
    assert [o["order_id"] for o in b["largest_changes"]] == [world["A"], world["C"], world["B"]]
    assert b["largest_changes"][0] == {
        "order_id": world["A"], "subtotal": 5000, "draft_total": 3000, "draft_rules": ["Z"], "optimal": True,
        "baseline_total": 3300, "delta": -300, "baseline_rules": ["P", "Y"], "rules_gained": ["Z"], "rules_lost": ["P", "Y"]}
    usage = {u["rule"]: u for u in s["rule_usage"]}
    assert usage["Z"] == {"rule": "Z", "draft_orders": 2, "baseline_orders": 0, "change": 2}
    assert usage["Y"]["change"] == -2 and usage["P"]["change"] == -2
    assert b["draft"]["source"] == "inline" and b["draft"]["rule_count"] == 1 and "version" not in b["draft"]
    assert b["truncated"] is False and b["skipped_invalid"] == 0 and "orders" not in b
    assert b["window"]["limit"] == 5000 and "until" not in b["window"]


@pytest.mark.postgres
def test_include_orders_and_top_n(client, world):
    b = sim(client, draft_rules=[RULE_Z], include_orders=True, top_n=1).json()
    assert [o["order_id"] for o in b["orders"]] == [world[n] for n in "ABC"]      # created_at order
    assert [o["order_id"] for o in b["largest_changes"]] == [world["A"]]
    assert sim(client, draft_rules=[RULE_Z], top_n=0).json()["largest_changes"] == []


@pytest.mark.postgres
def test_active_rules_give_zero_delta_and_version_equals_inline(client, world):
    ident = sim(client, base_version=1).json()
    assert ident["draft"]["source"] == "version" and ident["draft"]["version"] == 1
    s = ident["summary"]
    assert s["total_delta"] == 0 and s["orders_changed"] == 0 and ident["largest_changes"] == []
    assert all(u["change"] == 0 for u in s["rule_usage"])
    assert sim(client, draft_rules=[RULE_Y, RULE_P]).json()["draft"]["checksum"] == ident["draft"]["checksum"]

    assert client.post("/rule-sets", json={"rules": [RULE_Z]}).status_code == 201   # active is now v2
    by_v2 = sim(client, base_version=2).json()
    inline = sim(client, draft_rules=[RULE_Z]).json()
    assert by_v2["summary"] == inline["summary"] and by_v2["largest_changes"] == inline["largest_changes"]
    assert sim(client, base_version=1).json()["summary"]["total_delta"] == 0         # old version still simulatable


@pytest.mark.postgres
def test_window_forms_since_until_last_days_and_naive_utc(client, world):
    got = sim(client, draft_rules=[RULE_Z], since=iso(T0), until=iso(T0 + timedelta(hours=2)), include_orders=True).json()
    assert [o["order_id"] for o in got["orders"]] == [world["A"], world["B"]]        # half-open: C excluded
    assert got["window"]["until"].startswith("2026-11-20T14:00:00")
    naive = sim(client, draft_rules=[RULE_Z], since="2026-11-20T12:00:00", until="2026-11-20T14:00:00").json()
    assert naive["summary"] == got["summary"]

    now = datetime.now(timezone.utc)
    with app.state.db.connection() as conn:       # re-date: A 1 day ago, B 2 days ago, C 10 days ago
        for name, days in (("A", 1), ("B", 2), ("C", 10)):
            conn.execute("UPDATE quotes SET created_at = %s WHERE id = %s", (now - timedelta(days=days), world[name]))
    last3 = client.post("/simulations", json={"draft_rules": [RULE_Z], "last_days": 3, "include_orders": True}).json()
    assert {o["order_id"] for o in last3["orders"]} == {world["A"], world["B"]}
    since = datetime.fromisoformat(last3["window"]["since"].replace("Z", "+00:00"))
    assert abs((now - timedelta(days=3)) - since) < timedelta(minutes=2) and "until" not in last3["window"]
    assert client.post("/simulations", json={"draft_rules": [RULE_Z], "last_days": 30}).json()["summary"]["orders"] == 3


@pytest.mark.postgres
def test_limit_truncation_and_empty_window(client, world):
    b = sim(client, draft_rules=[RULE_Z], limit=2, include_orders=True).json()
    assert b["truncated"] is True and [o["order_id"] for o in b["orders"]] == [world["A"], world["B"]]
    assert sim(client, draft_rules=[RULE_Z], limit=3).json()["truncated"] is False
    empty = sim(client, draft_rules=[RULE_Z], since=iso(T0 + timedelta(days=90)))
    assert empty.status_code == 200 and empty.json()["summary"]["orders"] == 0 and empty.json()["summary"]["total_delta"] == 0


@pytest.mark.postgres
def test_max_evaluations_cap_is_reported(client, world):
    x = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
    assert sim(client, draft_rules=[x, RULE_Y], max_evaluations=1).json()["summary"]["orders_not_optimal"] > 0
    assert sim(client, draft_rules=[x, RULE_Y]).json()["summary"]["orders_not_optimal"] == 0


# ------------------------------------------------------------------ 422 in the existing envelope
def assert_422(r, field=None, text=None):
    assert r.status_code == 422, r.text
    b = r.json()
    assert b["error"] == "validation_failed" and set(b) == {"error", "message", "details"}
    blob = " ".join(f"{d['field']} {d['message']}" for d in b["details"])
    if field:
        assert field in blob, blob
    if text:
        assert text in blob, blob


@pytest.mark.postgres
def test_invalid_draft_rule_is_422_with_a_field_path(client, world):
    assert_422(sim(client, draft_rules=[{"id": "Q", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 150}]),
               field="draft_rules")
    assert_422(sim(client, draft_rules=[{"id": "Q", "type": "no_such_type"}]), field="draft_rules")
    assert_422(sim(client, draft_rules=[RULE_Y, dict(RULE_Y)]), text="duplicate rule ids")


@pytest.mark.postgres
@pytest.mark.parametrize("body,text", [
    ({"since": iso(T0)}, "exactly one of draft_rules or base_version"),
    ({"since": iso(T0), "draft_rules": [RULE_Z], "base_version": 1}, "exactly one of draft_rules or base_version"),
    ({"draft_rules": [RULE_Z]}, "give a window"),
    ({"draft_rules": [RULE_Z], "until": iso(T0)}, "give a window"),
    ({"draft_rules": [RULE_Z], "last_days": 3, "since": iso(T0)}, "not both"),
    ({"draft_rules": [RULE_Z], "last_days": 3, "until": iso(T0)}, "not both"),
    ({"draft_rules": [RULE_Z], "since": iso(T0), "until": iso(T0)}, "until must be after since"),
    ({"draft_rules": [RULE_Z], "since": iso(T0), "until": iso(T0 - timedelta(hours=1))}, "until must be after since"),
    ({"draft_rules": [RULE_Z], "since": iso(T0), "until": "2026-11-19T12:00:00"}, "until must be after since"),   # naive vs aware
])
def test_shape_errors_are_422(client, world, body, text):
    assert_422(client.post("/simulations", json=body), text=text)


@pytest.mark.postgres
@pytest.mark.parametrize("extra,field", [
    ({"limit": 0}, "limit"), ({"limit": 20_001}, "limit"), ({"limit": "5"}, "limit"), ({"limit": True}, "limit"),
    ({"top_n": -1}, "top_n"), ({"top_n": 1001}, "top_n"),
    ({"max_evaluations": 0}, "max_evaluations"), ({"max_evaluations": 200_001}, "max_evaluations"),
    ({"include_orders": "yes"}, "include_orders"),
    ({"unknown_field": 1}, "unknown_field"),
])
def test_bad_numeric_and_unknown_fields_are_422(client, world, extra, field):
    assert_422(sim(client, draft_rules=[RULE_Z], **extra), field=field)


@pytest.mark.postgres
@pytest.mark.parametrize("extra,field", [({"last_days": 0}, "last_days"), ({"last_days": 3651}, "last_days"),
                                         ({"last_days": 2.5}, "last_days")])
def test_bad_last_days_is_422(client, world, extra, field):
    assert_422(client.post("/simulations", json={"draft_rules": [RULE_Z], **extra}), field=field)


@pytest.mark.postgres
def test_bad_base_version_type_is_422_and_unknown_version_is_404(client, world):
    assert_422(sim(client, base_version=0), field="base_version")
    assert_422(sim(client, base_version="1"), field="base_version")
    r = sim(client, base_version=99)
    assert r.status_code == 404 and r.json()["error"] == "not_found" and "99" in r.json()["message"]


@pytest.mark.postgres
def test_service_level_value_error_maps_to_422_in_the_envelope(client, world, monkeypatch):
    def boom(**kw):
        raise ValueError("synthetic service validation error")
    monkeypatch.setattr(app.state.simulations, "run", boom)
    r = sim(client, draft_rules=[RULE_Z])
    assert r.status_code == 422 and r.json() == {"error": "validation_failed",
                                                 "message": "synthetic service validation error", "details": []}


# ------------------------------------------------------------------ busy / unavailable
@pytest.mark.postgres
def test_second_simulation_while_one_runs_is_429_with_retry_after(client, world):
    gate = app.state.simulations._gate
    assert gate.acquire(blocking=False)                     # a run is "in flight" on this worker
    try:
        r = sim(client, draft_rules=[RULE_Z])
        assert r.status_code == 429 and r.headers["Retry-After"] == "5"
        assert r.json()["error"] == "busy" and set(r.json()) == {"error", "message", "details"}
        assert_422(sim(client), text="exactly one")         # bad input is still 422, never "busy"
    finally:
        gate.release()
    assert sim(client, draft_rules=[RULE_Z]).status_code == 200


def test_without_a_database_it_is_503_and_invalid_bodies_are_still_422(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as c:
        r = c.post("/simulations", json={"draft_rules": [RULE_Z], "last_days": 7})
        assert r.status_code == 503 and r.json()["error"] == "unavailable" and "DATABASE_URL" in r.json()["message"]
        assert c.post("/simulations", json={"last_days": 7}).status_code == 422


# ------------------------------------------------------------------ read-only: publish and claims untouched
@pytest.mark.postgres
def test_simulating_never_publishes_or_changes_stored_data(client, world):
    before = snapshot()
    active_before = client.get("/rule-sets/active").json()
    for body in ({"draft_rules": [RULE_Z]}, {"draft_rules": [RULE_Z], "include_orders": True},
                 {"base_version": 1}, {"draft_rules": []}, {"draft_rules": [RULE_Z], "limit": 1}):
        assert sim(client, **body).status_code == 200
    assert snapshot() == before                                         # quotes, rule_sets, pointer, claims
    assert client.get("/rule-sets/active").json() == active_before      # same version, same checksum
    assert client.get("/rule-sets/2").status_code == 404                # the draft never became a version
    assert client.post("/quotes", json={"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": CARTS["C"]}}
                       ).json()["rule_set_version"] == 1                # new quotes still use the unchanged active set


@pytest.mark.postgres
def test_simulating_a_claim_rule_reserves_nothing_and_does_not_block_redeem(client):
    o1 = {"id": "O1", "type": "once_per_30_days", "target": {"sku": "shirt"}, "percent": 20}
    p1 = {"id": "P1", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}
    client.post("/rule-sets", json={"rules": [o1, p1]})
    body = {"cart": {"priced_at": "2026-11-28T10:00:00Z", "customer": {"customer_id": "c1"},
                     "lines": [{"sku": "shirt", "unit_price": 2000, "qty": 2}]}}
    q1 = client.post("/quotes", json=body).json()
    q2 = client.post("/quotes", json=body).json()
    assert q1["final_total"] == q2["final_total"] == 3200
    since = iso(datetime.now(timezone.utc) - timedelta(days=1))

    for _ in range(3):                                                   # simulate with the claim rule itself
        r = client.post("/simulations", json={"draft_rules": [o1, p1], "since": since})
        assert r.status_code == 200 and r.json()["summary"]["total_delta"] == 0
    assert snapshot()[-1] == 0                                           # no claim rows created

    r1 = client.post(f"/quotes/{q1['quote_id']}/redeem").json()          # the customer's claim is still free
    assert r1["redeemed"] is True and r1["claimed_rules"] == ["O1"] and r1["final_total"] == 3200
    assert snapshot()[-1] == 1                                           # exactly the redeem's own claim
    r2 = client.post(f"/quotes/{q2['quote_id']}/redeem").json()
    assert r2["redeemed"] is False and r2["lost_rules"] == ["O1"]        # contention behaves exactly as in Level 2
    before = snapshot()
    client.post("/simulations", json={"draft_rules": [o1], "since": since})
    assert snapshot() == before


# ------------------------------------------------------------------ misc
def test_endpoint_is_a_plain_def_so_it_runs_in_the_threadpool():
    assert not inspect.iscoroutinefunction(main.simulate_rules)


def test_openapi_documents_the_endpoint_and_its_errors():
    op = app.openapi()["paths"]["/simulations"]["post"]
    assert op["tags"] == ["simulation"] and {"200", "404", "422", "429", "503"} <= set(op["responses"])


def test_shipped_example_request_is_valid():
    import json
    from pathlib import Path
    from app.schemas import SimulationRequest
    body = json.loads(Path("docs/examples/simulations/simulate.json").read_text())
    req = SimulationRequest.model_validate(body)
    since, until = req.window()
    assert until is None and since < datetime.now(timezone.utc)
