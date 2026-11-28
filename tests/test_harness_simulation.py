"""Tests for harness/check_simulation.py (L3-C6) - no real server needed.

Two layers: (1) the harness's independent arithmetic is pinned to hand-computed numbers;
(2) the whole harness is driven against a tiny in-process fake of the documented API contract
(two "replicas" sharing state) and must report OK for a correct fake and FAIL for fakes that break
an invariant (wrong total, a simulation that publishes, a simulation that burns a claim).
The fake is NOT the app: it only proves the harness detects what it claims to detect.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import check_simulation as cs


# ---------------------------------------------------------------- (1) independent arithmetic
def test_expected_totals_are_hand_computed():
    # order 0: 1 tee @1000, 1 sock @600 -> baseline 10% off tees = 900 + 600
    assert cs.expected_total(0, 10) == 1500
    assert cs.expected_total(0, 25) == 1350
    assert cs.full_price(0) == 1600
    # order 4: 2 tees @1800 = 3600 (qty 1 + 4 % 3 = 2), 25% off = 2700, + sock
    assert cs.order_spec(4) == {"tee_price": 1800, "qty": 2}
    assert cs.expected_total(4, 25) == 2700 + 600


def test_every_scenario_price_makes_all_percentages_exact():
    for i in range(30):
        for pct in (cs.BASELINE_PCT, cs.DRAFT_PCT, 50):
            cs.expected_total(i, pct)                 # asserts exactness internally


def test_expected_summary_delta_is_draft_minus_baseline():
    s = cs.expected_summary(10, cs.DRAFT_PCT)
    assert s["total_delta"] == s["draft_total"] - s["baseline_total"] < 0
    none = cs.expected_summary(10, None)
    assert none["draft_total"] == sum(cs.full_price(i) for i in range(10))
    assert none["total_delta"] > 0                    # dropping the promotion costs customers more
    assert cs.expected_summary(7, cs.BASELINE_PCT)["total_delta"] == 0


# ---------------------------------------------------------------- (2) fake API
class FakeState:
    def __init__(self, *, wrong_total=False, simulation_publishes=False, simulation_burns_claim=False):
        self.lock = threading.Lock()
        self.rulesets: dict[int, list] = {}
        self.quotes: list[dict] = []
        self.redeemed: set[str] = set()
        self.claims: set[str] = set()
        self.tick = 0
        self.wrong_total = wrong_total
        self.simulation_publishes = simulation_publishes
        self.simulation_burns_claim = simulation_burns_claim

    @property
    def active(self):
        v = max(self.rulesets)
        return {"version": v, "checksum": f"sum{v}"}


def _price(cart, rules):
    pct = {r["target"]["sku"]: r["percent"] for r in rules
           if r["type"] in ("percentage_discount", "once_per_30_days")}
    total, used = 0, set()
    for l in cart["lines"]:
        p = pct.get(l["sku"], 0)
        gross = l["unit_price"] * l["qty"]
        total += gross - gross * p // 100
        if p:
            used.add(next(r["id"] for r in rules if r["target"]["sku"] == l["sku"]))
    return total, sorted(used)


def _handler(state: FakeState):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _err(self, status, error):
            self._send(status, {"error": error, "message": "x", "details": []})

        def do_GET(self):
            with state.lock:
                if self.path == "/ready":
                    return self._send(200, {"status": "ready"})
                if self.path == "/rule-sets/active":
                    return self._send(200, state.active) if state.rulesets else self._err(409, "conflict")
                if self.path.startswith("/rule-sets/"):
                    v = int(self.path.rsplit("/", 1)[1])
                    if v in state.rulesets:
                        return self._send(200, {"version": v, "checksum": f"sum{v}", "rules": state.rulesets[v]})
                    return self._err(404, "not_found")
            self._err(404, "not_found")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0)) or 0) or b"{}")
            with state.lock:
                if self.path == "/rule-sets":
                    v = len(state.rulesets) + 1
                    state.rulesets[v] = body["rules"]
                    return self._send(201, {"version": v, "checksum": f"sum{v}"})
                if self.path == "/quotes":
                    state.tick += 1
                    total, used = _price(body["cart"], state.rulesets[max(state.rulesets)])
                    q = {"quote_id": f"q{state.tick}", "rule_set_version": max(state.rulesets),
                         "final_total": total, "created_at": f"2026-11-28T10:00:00.{state.tick:06d}Z",
                         "cart": body["cart"], "rules": used}
                    state.quotes.append(q)
                    return self._send(201, {k: q[k] for k in ("quote_id", "rule_set_version", "final_total", "created_at")})
                if self.path.endswith("/redeem"):
                    qid = self.path.split("/")[2]
                    cust = next(q["cart"].get("customer", {}).get("customer_id") for q in state.quotes
                                if q["quote_id"] == qid)
                    won = cust not in state.claims
                    state.claims.add(cust)
                    return self._send(200, {"redeemed": won, "quote_id": qid})
                if self.path == "/simulations":
                    return self._simulate(body)
            self._err(404, "not_found")

        def _simulate(self, b):
            if ("draft_rules" in b) == ("base_version" in b) or ("since" in b) == ("last_days" in b):
                return self._err(422, "validation_failed")
            if b.get("limit", 1) > 20000:
                return self._err(422, "validation_failed")
            if "draft_rules" in b:
                rules = b["draft_rules"]
                if any(r.get("type") not in ("percentage_discount", "once_per_30_days") or r.get("percent", 0) > 100
                       for r in rules):
                    return self._err(422, "validation_failed")
                source, version = "inline", None
            else:
                version = b["base_version"]
                if version not in state.rulesets:
                    return self._err(404, "not_found")
                rules, source = state.rulesets[version], "version"
            if state.simulation_publishes:
                state.rulesets[len(state.rulesets) + 1] = rules
            if state.simulation_burns_claim:
                state.claims.update(q["cart"].get("customer", {}).get("customer_id") for q in state.quotes)
            orders = []
            for q in state.quotes:
                if q["created_at"] < b["since"]:
                    continue
                total, used = _price(q["cart"], rules)
                if state.wrong_total:
                    total += 1
                orders.append({"order_id": q["quote_id"], "draft_total": total, "draft_rules": used,
                               "baseline_total": q["final_total"], "delta": total - q["final_total"],
                               "baseline_rules": q["rules"]})
            usage = {}
            for o in orders:
                for r in o["draft_rules"]:
                    usage.setdefault(r, [0, 0])[0] += 1
                for r in o["baseline_rules"]:
                    usage.setdefault(r, [0, 0])[1] += 1
            summary = {"orders": len(orders), "orders_changed": sum(1 for o in orders if o["delta"]),
                       "baseline_total": sum(o["baseline_total"] for o in orders),
                       "draft_total": sum(o["draft_total"] for o in orders),
                       "total_delta": sum(o["delta"] for o in orders),
                       "rule_usage": [{"rule": r, "draft_orders": d, "baseline_orders": bo, "change": d - bo}
                                      for r, (d, bo) in sorted(usage.items())]}
            top = sorted(orders, key=lambda o: (-abs(o["delta"]), o["order_id"]))[:b.get("top_n", 10)]
            out = {"draft": {"source": source, "rule_count": len(rules),
                             "checksum": f"sum{version}" if version else "inline-sum"},
                   "summary": summary, "largest_changes": top}
            if b.get("include_orders"):
                out["orders"] = orders
            if source == "inline" and rules == state.rulesets.get(max(state.rulesets)):
                out["draft"]["checksum"] = state.active["checksum"]
            self._send(200, out)

    return H


@pytest.fixture
def fake_replicas():
    servers, state_box = [], {}

    def start(**flags):
        state = FakeState(**flags)
        urls = []
        for _ in range(2):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append(srv)
            urls.append(f"http://127.0.0.1:{srv.server_address[1]}")
        state_box["state"] = state
        return urls, state

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def run(urls, capsys, orders=12):
    argv = ["--orders", str(orders)]
    for u in urls:
        argv += ["--base-url", u]
    code = cs.main(argv)
    return code, capsys.readouterr().out


def test_harness_passes_against_a_correct_fake(fake_replicas, capsys):
    urls, _ = fake_replicas()
    code, out = run(urls, capsys)
    assert code == 0, out
    assert "SIMULATION CHECK OK" in out and "[FAIL]" not in out
    assert out.count("[PASS]") >= 30


def test_harness_fails_when_totals_are_off_by_one(fake_replicas, capsys):
    urls, _ = fake_replicas(wrong_total=True)
    code, out = run(urls, capsys)
    assert code == 1
    assert "total_delta == 0" in out and "[FAIL]" in out


def test_harness_fails_when_a_simulation_publishes_a_version(fake_replicas, capsys):
    urls, _ = fake_replicas(simulation_publishes=True)
    code, out = run(urls, capsys)
    assert code == 1
    assert "[FAIL] active version and checksum unchanged" in out or "[FAIL] no draft ever became a version" in out


def test_harness_fails_when_a_simulation_burns_a_claim(fake_replicas, capsys):
    urls, _ = fake_replicas(simulation_burns_claim=True)
    code, out = run(urls, capsys)
    assert code == 1
    assert "[FAIL] customer can still redeem afterwards" in out


def test_harness_reports_foreign_traffic_in_the_window(fake_replicas, capsys):
    urls, state = fake_replicas()
    # a pre-existing quote from "someone else" timestamped inside the harness window would be counted
    orig = cs.phase_setup

    def setup_with_noise(rep, base_urls, n):
        ctx = orig(rep, base_urls, n)
        cs.create_quote(base_urls[0], cs.order_cart(0))      # extra quote after the window start
        return ctx

    cs.phase_setup = setup_with_noise
    try:
        code, out = run(urls, capsys)
    finally:
        cs.phase_setup = orig
    assert code == 1 and "other quote traffic?" in out


def test_harness_stops_early_when_a_replica_is_not_ready(capsys):
    code = cs.main(["--base-url", "http://127.0.0.1:9"])     # nothing listens there
    assert code == 1 and "replicas not ready" in capsys.readouterr().out
