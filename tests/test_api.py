import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import EXAMPLE_REQUEST
from harness._common import load_golden

client = TestClient(app)
EXAMPLES = sorted((pathlib.Path(__file__).resolve().parent.parent / "docs" / "examples").glob("*.request.json"))


def post(body):
    return client.post("/quote", json=body)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_quote_pdf_example_greedy_is_wrong():
    r = post(EXAMPLE_REQUEST)
    assert r.status_code == 200
    b = r.json()
    assert b["final_total"] == 3400 and b["final_discount"] == 1600 and b["optimal"] is True
    assert b["version"] == 12
    assert b["applied"] == [{"rule": "Y", "kind": "unit", "units": ["shirt#1", "shirt#2"], "saving": 1600}]
    assert b["rejected"][0]["rule"] == "X" and b["rejected"][0]["reason"] == "worse_total"
    assert [l["payable"] for l in b["lines"]] == [2400, 1000]


@pytest.mark.parametrize("case", load_golden(), ids=lambda c: c["id"])
def test_all_golden_carts_through_http(case):
    r = post({"cart": case["cart"], "rules": case["rules"]})
    assert r.status_code == 200, r.text
    b = r.json()
    exp = case["expected"]
    assert b["final_total"] == exp["total"]
    assert sorted(a["rule"] for a in b["applied"]) == exp["applied"]
    assert {x["rule"] for x in b["rejected"]} == set(exp["rejected"])
    assert sum(l["discount"] for l in b["lines"]) == b["final_discount"]


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_documented_examples_still_match(path):
    expected = json.loads(path.with_name(path.name.replace(".request.", ".response.")).read_text())
    r = post(json.loads(path.read_text()))
    assert r.status_code == expected["status"]
    assert r.json() == expected["body"]


def test_quote_is_read_only_and_deterministic_over_http():
    first = post(EXAMPLE_REQUEST).text
    assert all(post(EXAMPLE_REQUEST).text == first for _ in range(50))


def test_empty_rules_and_qty_default():
    r = post({"cart": {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "a", "unit_price": 500}]}})
    assert r.status_code == 200 and r.json()["final_total"] == 500 and r.json()["applied"] == []


def test_many_irrelevant_rules_are_fine():
    rules = [{"id": f"r{i}", "type": "percentage_discount", "target": {"sku": f"nope{i}"}, "percent": 10} for i in range(500)]
    r = post({"cart": EXAMPLE_REQUEST["cart"], "rules": rules})
    assert r.status_code == 200 and r.json()["final_total"] == 5000
    assert len(r.json()["rejected"]) == 500


def test_search_cap_reports_not_optimal():
    cart = {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "shirt", "unit_price": 2000, "qty": 6}, {"sku": "cap", "unit_price": 1000, "qty": 3}]}
    body = {"cart": cart, "rules": EXAMPLE_REQUEST["rules"], "max_evaluations": 2}
    b = post(body).json()
    assert b["optimal"] is False
    assert all(r["reason"] != "worse_total" for r in b["rejected"])
    assert post({**body, "max_evaluations": 50000}).json()["optimal"] is True


def _bad(**over):
    body = json.loads(json.dumps(EXAMPLE_REQUEST))
    body.update(over)
    return body


def _cart(**line):
    return {"priced_at": "2026-11-28T10:00:00Z", "lines": [{"sku": "a", "unit_price": 100, "qty": 1, **line}]}


@pytest.mark.parametrize("body,field_part", [
    ({}, "cart"),
    (_bad(cart=_cart(unit_price=10.5)), "unit_price"),
    (_bad(cart=_cart(unit_price=-1)), "unit_price"),
    (_bad(cart=_cart(qty=0)), "qty"),
    (_bad(cart={"lines": []}), "cart"),
    (_bad(cart={"priced_at": "not-a-date", "lines": [{"sku": "a", "unit_price": 1}]}), "priced_at"),
    (_bad(rules=[{"id": "x", "type": "teleport"}]), "rules"),
    (_bad(rules=[{"id": "x", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 0}]), "rules"),
    (_bad(rules=[{"id": "x", "type": "percentage_discount", "target": {"sku": "a"}, "percent": 12.345}]), "rules"),
    (_bad(rules=[{"id": "x", "type": "fixed_discount", "target": {"sku": "a"}, "amount": 1.5}]), "amount"),
    (_bad(rules=[{"id": "x", "type": "fixed_discount", "target": {"sku": "a", "category": "b"}, "amount": 5}]), "target"),
    (_bad(rules=[{"id": "x", "type": "buy_x_get_y", "buy": {"sku": "a", "qty": 1}, "get": {"sku": "b", "qty": 1}, "stackable": True}]), "rules"),
    (_bad(rules=[EXAMPLE_REQUEST["rules"][1], EXAMPLE_REQUEST["rules"][1]]), "rules"),
    (_bad(max_evaluations=0), "max_evaluations"),
    (_bad(surprise=1), "surprise"),
])
def test_invalid_requests_get_readable_422(body, field_part):
    r = post(body)
    assert r.status_code == 422
    b = r.json()
    assert b["error"] == "validation_failed" and b["details"]
    assert all(d["field"] and d["message"] for d in b["details"])
    assert any(field_part in d["field"] for d in b["details"]), b


def test_duplicate_rule_id_message_names_the_id():
    r = post(_bad(rules=[EXAMPLE_REQUEST["rules"][1], EXAMPLE_REQUEST["rules"][1]]))
    assert "duplicate rule ids" in json.dumps(r.json()) and "'Y'" in json.dumps(r.json())


def test_non_json_body_is_422_not_500():
    r = client.post("/quote", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 422 and r.json()["error"] == "validation_failed"


def test_wrong_method_and_unknown_route():
    assert client.get("/quote").status_code == 405
    assert client.get("/nope").status_code == 404


def test_openapi_documents_quote_with_example():
    spec = client.get("/openapi.json").json()
    assert "/quote" in spec["paths"] and "/health" in spec["paths"]
    assert spec["components"]["schemas"]["QuoteRequest"]["examples"][0]["rule_set_version"] == 12
    assert client.get("/docs").status_code == 200
