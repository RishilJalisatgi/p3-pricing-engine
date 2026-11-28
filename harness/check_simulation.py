"""Level 3 simulation harness (L3-C6). Exit 0 = all checks pass, 1 = any failure.

Against two running replicas sharing one PostgreSQL (docker compose up, or two uvicorn processes)
this verifies, end to end over HTTP, that `POST /simulations`:

  1. gives ZERO delta for the active rules (via `base_version` and via an inline copy of the same
     rules, which must also carry the version's checksum);
  2. matches an INDEPENDENT calculation for modified drafts: expected totals are computed here with
     plain integer arithmetic (no app code imported), per order and in total, plus the rule-usage
     change and `draft_total - baseline_total == total_delta`;
  3. returns the same answer on every replica for the same request;
  4. leaves publishing and claims untouched: the active version/checksum are unchanged, the draft
     never becomes a version, and a once-per-30-days offer simulated several times can still be
     redeemed by its customer afterwards;
  5. rejects bad input in the existing envelope: 422 for invalid rules / window / both-or-neither
     draft sources, 404 for an unknown version.

PRECONDITION: no other quote traffic while it runs. The window starts at this run's first quote and
the run asserts that it sees exactly the quotes it created (otherwise it says so and fails).
It publishes ONE new rule-set version (the scenario's baseline) and creates stored quotes.

Usage (from the project root):
  python -m harness.check_simulation
  python -m harness.check_simulation --orders 60 --base-url http://localhost:8000 --base-url http://localhost:8001
"""
import argparse
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from harness._common import PRICED_AT, http_json, publish_and_wait

# ---------------------------------------------------------------- scenario (all amounts are minor units)
# Prices are multiples of 200 so 10% / 25% / 50% of a unit price are whole numbers: the expected totals
# below need no rounding rule, so this calculation shares no assumption (or code) with the engine.
BASELINE_PCT = 10
DRAFT_PCT = 25
TEE_PRICES = [1000, 1200, 1400, 1600, 1800]
SOCK_PRICE = 600
GIFT_PRICE = 2000
ONCE_PCT = 20

BASELINE_RULES = [
    {"id": "T10", "type": "percentage_discount", "target": {"sku": "tee"}, "percent": BASELINE_PCT},
    {"id": "O1", "type": "once_per_30_days", "percent": ONCE_PCT, "target": {"sku": "gift"}},
]
DRAFT_TEE25 = [{"id": "D25", "type": "percentage_discount", "target": {"sku": "tee"}, "percent": DRAFT_PCT}]
DRAFT_NONE: list[dict] = []
DRAFT_ONCE = [{"id": "O1", "type": "once_per_30_days", "percent": ONCE_PCT, "target": {"sku": "gift"}}]


def order_spec(i: int) -> dict:
    """The i-th scenario cart: `qty` tees at a varying price plus one sock (no rule targets socks)."""
    return {"tee_price": TEE_PRICES[i % len(TEE_PRICES)], "qty": 1 + i % 3}


def order_cart(i: int) -> dict:
    s = order_spec(i)
    return {"priced_at": PRICED_AT, "lines": [
        {"sku": "tee", "unit_price": s["tee_price"], "qty": s["qty"]},
        {"sku": "sock", "unit_price": SOCK_PRICE, "qty": 1}]}


def expected_total(i: int, percent: int) -> int:
    """Independent price of cart i with `percent` off the tees: integer arithmetic only."""
    s = order_spec(i)
    tees = s["tee_price"] * s["qty"]
    assert tees * percent % 100 == 0, "scenario prices must make the percentage exact"
    return tees - tees * percent // 100 + SOCK_PRICE


def draft_price(i: int, percent: int | None) -> int:
    """Independent price of cart i under a draft giving `percent` off the tees (None = no promotions)."""
    return expected_total(i, percent) if percent is not None else full_price(i)


def full_price(i: int) -> int:
    s = order_spec(i)
    return s["tee_price"] * s["qty"] + SOCK_PRICE


def expected_summary(n: int, draft_percent: int | None) -> dict:
    """Expected totals for orders 0..n-1 quoted under the baseline and simulated under a draft."""
    base = sum(expected_total(i, BASELINE_PCT) for i in range(n))
    draft = sum(draft_price(i, draft_percent) for i in range(n))
    return {"baseline_total": base, "draft_total": draft, "total_delta": draft - base}


# ---------------------------------------------------------------- plumbing
class Report:
    def __init__(self):
        self.failures: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))
        if not ok:
            self.failures.append(name)
        return ok


def create_quote(url: str, cart: dict) -> dict:
    status, body = http_json("POST", f"{url}/quotes", {"cart": cart})
    if status != 201:
        raise RuntimeError(f"POST {url}/quotes -> {status} {body}")
    return body


def simulate(url: str, body: dict, timeout: float = 120.0):
    """POST /simulations; a 429 (another simulation running on that worker) is retried a few times."""
    for _ in range(6):
        status, out = http_json("POST", f"{url}/simulations", body, timeout=timeout)
        if status != 429:
            return status, out
        time.sleep(5)
    return status, out


def is_envelope(body: dict) -> bool:
    return isinstance(body, dict) and {"error", "message"} <= set(body)


def usage(summary: dict) -> dict[str, tuple]:
    return {u["rule"]: (u["draft_orders"], u["baseline_orders"], u["change"]) for u in summary["rule_usage"]}


# ---------------------------------------------------------------- phases
def phase_setup(rep: Report, base_urls: list[str], n: int) -> dict:
    version = publish_and_wait(base_urls, BASELINE_RULES, "simulation harness baseline")
    with ThreadPoolExecutor(max_workers=16) as pool:   # spread over both replicas
        quotes = list(pool.map(lambda i: create_quote(base_urls[i % len(base_urls)], order_cart(i)), range(n)))
    ok = all(q["rule_set_version"] == version and q["final_total"] == expected_total(i, BASELINE_PCT)
             for i, q in enumerate(quotes))
    rep.check(f"{n} baseline quotes created under v{version} match the independent baseline", ok)
    since = min(q["created_at"] for q in quotes)
    status, active = http_json("GET", f"{base_urls[0]}/rule-sets/active")
    return {"version": version, "since": since, "active_before": active, "status": status, "n": n}


def phase_zero_delta(rep: Report, base_urls: list[str], ctx: dict) -> None:
    n, version = ctx["n"], ctx["version"]
    window = {"since": ctx["since"]}
    status, by_version = simulate(base_urls[0], {"base_version": version, **window})
    s = by_version.get("summary", {})
    rep.check("active rules via base_version: total_delta == 0", status == 200 and s.get("total_delta") == 0,
              f"{status} delta={s.get('total_delta')}")
    rep.check("... over exactly the harness's orders, none changed", s.get("orders") == n and s.get("orders_changed") == 0,
              f"orders={s.get('orders')} (expected {n}; other quote traffic?) changed={s.get('orders_changed')}")
    rep.check("... baseline total equals the independent calculation",
              s.get("baseline_total") == expected_summary(n, BASELINE_PCT)["draft_total"],
              f"got {s.get('baseline_total')}")

    status, rs = http_json("GET", f"{base_urls[0]}/rule-sets/{version}")
    status2, inline = simulate(base_urls[-1], {"draft_rules": rs.get("rules", []), **window})
    rep.check("active rules inline (other replica): total_delta == 0",
              status == 200 and status2 == 200 and inline.get("summary", {}).get("total_delta") == 0,
              f"{status2} delta={inline.get('summary', {}).get('total_delta')}")
    rep.check("inline copy carries the version's checksum",
              inline.get("draft", {}).get("checksum") == by_version.get("draft", {}).get("checksum")
              == rs.get("checksum"))


def phase_modified_drafts(rep: Report, base_urls: list[str], ctx: dict) -> None:
    n = ctx["n"]
    window = {"since": ctx["since"]}
    for label, draft, pct, rule in (("25% off tees", DRAFT_TEE25 + DRAFT_ONCE, DRAFT_PCT, "D25"),
                                    ("no promotions", DRAFT_NONE, None, None)):
        exp = expected_summary(n, pct)
        answers = []
        for url in base_urls:                                   # same request on every replica
            status, out = simulate(url, {"draft_rules": draft, "top_n": 3, "include_orders": True, **window})
            answers.append((status, out))
        status, out = answers[0]
        s = out.get("summary", {})
        rep.check(f"[{label}] totals match the independent calculation",
                  status == 200 and (s.get("baseline_total"), s.get("draft_total"), s.get("total_delta")) ==
                  (exp["baseline_total"], exp["draft_total"], exp["total_delta"]),
                  f"got base/draft/delta {s.get('baseline_total')}/{s.get('draft_total')}/{s.get('total_delta')} "
                  f"expected {exp['baseline_total']}/{exp['draft_total']}/{exp['total_delta']}")
        rep.check(f"[{label}] draft_total - baseline_total == total_delta",
                  s.get("draft_total", 0) - s.get("baseline_total", 0) == s.get("total_delta"))
        rep.check(f"[{label}] per-order draft/baseline totals match (order ids are opaque, compared as sets)",
                  _per_order_ok(out.get("orders") or [], n, pct) and
                  all(o["delta"] == o["draft_total"] - o["baseline_total"] for o in out.get("orders") or []))
        u = usage(s) if s else {}
        want = {"T10": (0, n, -n)}
        if rule:
            want[rule] = (n, 0, n)
        rep.check(f"[{label}] rule usage change: lost T10 on {n} orders" + (f", gained {rule}" if rule else ""),
                  all(u.get(k) == v for k, v in want.items()), f"got {u}")
        rep.check(f"[{label}] identical response on every replica",
                  all(a == answers[0] for a in answers[1:]))
        top = out.get("largest_changes", [])
        deltas = [abs(o["delta"]) for o in top]
        rep.check(f"[{label}] largest_changes: top_n=3, ranked by |delta|",
                  len(top) == min(3, n) and deltas == sorted(deltas, reverse=True))


def _per_order_ok(orders: list[dict], n: int, pct: int | None) -> bool:
    """Order ids are opaque (quote ids), so compare per-order results as sorted (baseline, draft) pairs."""
    want = sorted((expected_total(i, BASELINE_PCT), draft_price(i, pct)) for i in range(n))
    got = sorted((o["baseline_total"], o["draft_total"]) for o in orders)
    return len(orders) == n and got == want


def phase_untouched(rep: Report, base_urls: list[str], ctx: dict) -> None:
    status, active = http_json("GET", f"{base_urls[0]}/rule-sets/active")
    before = ctx["active_before"]
    rep.check("active version and checksum unchanged by simulations",
              status == 200 and (active.get("version"), active.get("checksum")) ==
              (before.get("version"), before.get("checksum")),
              f"before v{before.get('version')} after v{active.get('version')}")
    status, _ = http_json("GET", f"{base_urls[0]}/rule-sets/{ctx['version'] + 1}")
    rep.check("no draft ever became a version (next version does not exist)", status == 404, f"status {status}")

    # claims: simulate the once-per-30-days offer repeatedly, then the customer must still win the redeem
    customer = f"sim-{uuid.uuid4().hex[:12]}"
    cart = {"priced_at": PRICED_AT, "customer": {"customer_id": customer},
            "lines": [{"sku": "gift", "unit_price": GIFT_PRICE, "qty": 1}]}
    q = create_quote(base_urls[0], cart)
    rep.check("customer quote priced WITH the once-per-30-days offer",
              q["final_total"] == GIFT_PRICE - GIFT_PRICE * ONCE_PCT // 100, f"total {q['final_total']}")
    outs = [simulate(base_urls[i % len(base_urls)], {"draft_rules": DRAFT_ONCE, "since": q["created_at"]})
            for i in range(4)]
    rep.check("simulating the offer 4x: always zero delta, one order",
              all(s == 200 and o["summary"]["total_delta"] == 0 and o["summary"]["orders"] == 1 for s, o in outs),
              f"{[(s, o.get('summary', {}).get('orders')) for s, o in outs]}")
    status, red = http_json("POST", f"{base_urls[-1]}/quotes/{q['quote_id']}/redeem", {})
    rep.check("customer can still redeem afterwards (simulations reserved no claim)",
              status == 200 and red.get("redeemed") is True, f"{status} {red}")


def phase_errors(rep: Report, base_urls: list[str], ctx: dict) -> None:
    url, since = base_urls[0], ctx["since"]
    bad_rule = [{"id": "BAD", "type": "percentage_discount", "target": {"sku": "tee"}, "percent": 150}]
    cases = {
        "invalid draft rule (percent 150)": {"draft_rules": bad_rule, "since": since},
        "unknown rule type": {"draft_rules": [{"id": "X", "type": "nope"}], "since": since},
        "draft_rules and base_version together": {"draft_rules": DRAFT_NONE, "base_version": ctx["version"], "since": since},
        "neither draft_rules nor base_version": {"since": since},
        "no window": {"draft_rules": DRAFT_NONE},
        "since mixed with last_days": {"draft_rules": DRAFT_NONE, "since": since, "last_days": 7},
        "limit above the cap": {"draft_rules": DRAFT_NONE, "since": since, "limit": 20001},
    }
    for name, body in cases.items():
        status, out = simulate(url, body)
        rep.check(f"422 in the error envelope: {name}", status == 422 and is_envelope(out) and
                  out.get("error") == "validation_failed", f"{status} {str(out)[:120]}")
    status, out = simulate(url, {"base_version": ctx["version"] + 1000, "since": since})
    rep.check("404 for an unknown version", status == 404 and is_envelope(out) and out.get("error") == "not_found",
              f"{status} {str(out)[:120]}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", action="append",
                    help="replica base URL (repeatable); default http://localhost:8000 and :8001")
    ap.add_argument("--orders", type=int, default=60, help="stored quotes to simulate over (default 60)")
    args = ap.parse_args(argv)
    base_urls = args.base_url or ["http://localhost:8000", "http://localhost:8001"]
    rep = Report()

    for url in base_urls:
        try:
            status, _ = http_json("GET", f"{url}/ready", timeout=5)
        except OSError as exc:                                  # connection refused / timeout
            status = f"unreachable ({exc})"
        if not rep.check(f"{url} ready", status == 200, f"status {status}"):
            print("SIMULATION CHECK FAILED (replicas not ready)")
            return 1

    ctx = phase_setup(rep, base_urls, args.orders)
    phase_zero_delta(rep, base_urls, ctx)
    phase_modified_drafts(rep, base_urls, ctx)
    phase_untouched(rep, base_urls, ctx)
    phase_errors(rep, base_urls, ctx)

    print("SIMULATION CHECK " + ("FAILED: " + ", ".join(rep.failures) if rep.failures else "OK"))
    return 1 if rep.failures else 0


if __name__ == "__main__":
    sys.exit(main())
