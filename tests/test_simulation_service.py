"""L3-C4: simulation service (draft inline or by version, window, caps, busy guard, read-only).

Needs PostgreSQL. Quotes are created by the REAL QuoteService under v1 and then given explicit
created_at values, so the baseline is exactly what was actually quoted.
"""
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

from app.engine.models import Cart
from app.engine.rules import parse_rules
from app.orders import OrderSource
from app.quotes import QuoteService
from app.rulesets import RuleSetCache, RuleSetStore, checksum_of, dump_rules
from app.simulation import (DEFAULT_SIM_ORDERS, MAX_SIM_ORDERS, SimulationBusy, SimulationNotFound,
                            SimulationService)

pytestmark = pytest.mark.postgres

T0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
NOW = "2026-11-28T10:00:00Z"
RULE_Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
RULE_P = {"id": "P", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100}
RULE_Z = {"id": "Z", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 50}
V1 = [RULE_Y, RULE_P]
DRAFT = [RULE_Z]

# A: 2 shirts@2000 + cap@1000 | B: cap only | C: 1 shirt
CARTS = {
    "A": [{"sku": "shirt", "unit_price": 2000, "qty": 2}, {"sku": "cap", "unit_price": 1000}],
    "B": [{"sku": "cap", "unit_price": 1000}],
    "C": [{"sku": "shirt", "unit_price": 2000}],
}


def mkcart(name) -> Cart:
    return Cart.model_validate({"priced_at": NOW, "lines": CARTS[name]})


@pytest.fixture
def world(db):
    """v1 published, quotes A, B, C created under v1 at T0, T0+1h, T0+2h. Returns a namespace."""
    cache = RuleSetCache(RuleSetStore(db), poll_ms=0)
    cache.publish(parse_rules(V1))
    quotes = QuoteService(db, cache)
    ids = {}
    for hours, name in enumerate("ABC"):
        q = quotes.create(mkcart(name))
        ids[name] = str(q.id)
        with db.connection() as conn:
            conn.execute("UPDATE quotes SET created_at = %s WHERE id = %s", (T0 + timedelta(hours=hours), q.id))
    return type("W", (), {"db": db, "cache": cache, "ids": ids, "svc": SimulationService(db, cache)})


def snapshot(db):
    """Everything a simulation must not change."""
    with db.connection() as conn:
        q = conn.execute("SELECT count(*) AS n, md5(string_agg(t::text, '|' ORDER BY id)) AS h FROM quotes t").fetchone()
        rs = conn.execute("SELECT count(*) AS n, md5(string_agg(t::text, '|' ORDER BY version)) AS h FROM rule_sets t").fetchone()
        ptr = conn.execute("SELECT version, activated_at FROM active_rule_set WHERE id = 1").fetchone()
        claims = conn.execute("SELECT count(*) AS n FROM offer_claims").fetchone()
    return (q["n"], q["h"], rs["n"], rs["h"], ptr["version"], ptr["activated_at"], claims["n"])


# --------------------------------------------------------------- baseline sanity
def test_fixture_baselines_are_what_v1_really_quoted(world):
    got = {o.order_id: (o.baseline_total, o.baseline_rules) for o in OrderSource(world.db).fetch(T0).orders}
    assert got == {world.ids["A"]: (3300, ("P", "Y")), world.ids["B"]: (900, ("P",)), world.ids["C"]: (1200, ("Y",))}


# --------------------------------------------------------------- inline draft, hand-computed
def test_inline_draft_matches_hand_computed_deltas(world):
    """Draft Z = 50% off shirts. A: 3300 -> 3000, B: 900 -> 1000 (loses P), C: 1200 -> 1000."""
    out = world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    s = out["summary"]
    assert (s["orders"], s["orders_compared"], s["orders_changed"], s["orders_cheaper"], s["orders_costlier"]) == (3, 3, 3, 2, 1)
    assert (s["baseline_total"], s["draft_total"], s["total_delta"]) == (5400, 5000, -400)
    by_id = {o["order_id"]: o for o in out["orders"]}
    a, b, c = (by_id[world.ids[n]] for n in "ABC")
    assert (a["draft_total"], a["delta"], a["rules_gained"], a["rules_lost"]) == (3000, -300, ["Z"], ["P", "Y"])
    assert (b["draft_total"], b["delta"], b["rules_gained"], b["rules_lost"], b["draft_rules"]) == (1000, 100, [], ["P"], [])
    assert (c["draft_total"], c["delta"], c["rules_gained"], c["rules_lost"]) == (1000, -200, ["Z"], ["Y"])
    usage = {u["rule"]: u for u in s["rule_usage"]}
    assert usage["Z"] == {"rule": "Z", "draft_orders": 2, "baseline_orders": 0, "change": 2}
    assert usage["Y"] == {"rule": "Y", "draft_orders": 0, "baseline_orders": 2, "change": -2}
    assert usage["P"] == {"rule": "P", "draft_orders": 0, "baseline_orders": 2, "change": -2}
    assert [o["order_id"] for o in out["largest_changes"]] == [world.ids["A"], world.ids["C"], world.ids["B"]]
    assert out["draft"] == {"source": "inline", "rule_count": 1, "checksum": checksum_of(dump_rules(parse_rules(DRAFT)))}
    assert out["truncated"] is False and out["skipped_invalid"] == 0
    assert [o["order_id"] for o in out["orders"]] == [world.ids[n] for n in "ABC"]      # created_at order


def test_response_is_json_ready(world):
    out = world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    assert json.loads(json.dumps(out)) == out


def test_deltas_equal_independent_price_cart_calculation(world):
    from app.engine.quote import price_cart
    rules = parse_rules(DRAFT)
    out = world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    for name in "ABC":
        o = next(x for x in out["orders"] if x["order_id"] == world.ids[name])
        assert o["draft_total"] == price_cart(mkcart(name), rules)["final_total"]


# --------------------------------------------------------------- identity => zero delta
def test_identity_inline_draft_gives_zero_delta(world):
    out = world.svc.run(since=T0, draft_rules=V1, include_orders=True)
    s = out["summary"]
    assert s["total_delta"] == 0 and s["orders_changed"] == s["orders_cheaper"] == s["orders_costlier"] == 0
    assert s["baseline_total"] == s["draft_total"] == 5400
    assert out["largest_changes"] == []
    assert all(o["delta"] == 0 and not o["rules_gained"] and not o["rules_lost"] for o in out["orders"])
    assert all(u["change"] == 0 for u in s["rule_usage"])
    assert out["draft"]["checksum"] == world.cache.current().checksum        # same canonical rules as v1


def test_identity_via_active_version_gives_zero_delta(world):
    out = world.svc.run(since=T0, base_version=world.cache.current().version)
    assert out["draft"] == {"source": "version", "version": 1, "rule_count": 2, "checksum": world.cache.current().checksum}
    assert out["summary"]["total_delta"] == 0 and out["summary"]["orders_changed"] == 0


# --------------------------------------------------------------- base_version
def test_base_version_equals_inline_with_same_rules_and_ignores_the_active_pointer(world):
    v2 = world.cache.publish(parse_rules(DRAFT))                              # active is now v2
    inline = world.svc.run(since=T0, draft_rules=DRAFT)
    by_v2 = world.svc.run(since=T0, base_version=2)
    assert by_v2["summary"] == inline["summary"] and by_v2["largest_changes"] == inline["largest_changes"]
    assert by_v2["draft"]["checksum"] == inline["draft"]["checksum"] == v2.checksum
    # an OLD version can be simulated too, whatever is active
    old = world.svc.run(since=T0, base_version=1)
    assert old["draft"]["version"] == 1 and old["summary"]["total_delta"] == 0
    assert world.cache.current().version == 2


def test_base_version_loads_from_db_on_a_cold_cache(world):
    """A replica that never saw version 1 in memory still resolves it (one read, no side effects)."""
    cold = RuleSetCache(RuleSetStore(world.db), poll_ms=0)
    svc = SimulationService(world.db, cold)
    before = snapshot(world.db)
    assert svc.run(since=T0, base_version=1)["summary"]["total_delta"] == 0
    assert cold.current() is None                                             # active pointer not adopted
    assert snapshot(world.db) == before


def test_unknown_base_version_is_a_clear_error(world):
    with pytest.raises(SimulationNotFound, match="version 99"):
        world.svc.run(since=T0, base_version=99)


@pytest.mark.parametrize("bad", [0, -1, True, "1", 1.0])
def test_base_version_must_be_a_positive_int(world, bad):
    with pytest.raises(ValueError):
        world.svc.run(since=T0, base_version=bad)


# --------------------------------------------------------------- input validation
def test_exactly_one_of_draft_and_version(world):
    with pytest.raises(ValueError, match="exactly one"):
        world.svc.run(since=T0)
    with pytest.raises(ValueError, match="exactly one"):
        world.svc.run(since=T0, draft_rules=DRAFT, base_version=1)


def test_empty_draft_list_is_a_valid_no_promotions_draft(world):
    """No promotions at all: every order costs its subtotal (5000 + 1000 + 2000) vs 5400 actually quoted."""
    out = world.svc.run(since=T0, draft_rules=[])
    s = out["summary"]
    assert out["draft"]["rule_count"] == 0
    assert (s["baseline_total"], s["draft_total"], s["total_delta"], s["orders_costlier"]) == (5400, 8000, 2600, 3)


@pytest.mark.parametrize("bad", [
    [{"id": "Q", "type": "no_such_type"}],
    [{"id": "Q", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 150}],
    [dict(RULE_Y), dict(RULE_Y)],                       # duplicate ids
    {"id": "Y"},                                        # not a list
    "nonsense",
])
def test_invalid_draft_raises_value_error_and_does_not_poison_the_service(world, bad):
    with pytest.raises(ValueError):                     # pydantic.ValidationError is a ValueError
        world.svc.run(since=T0, draft_rules=bad)
    assert world.svc.run(since=T0, draft_rules=DRAFT)["summary"]["orders"] == 3   # gate not leaked


@pytest.mark.parametrize("kw", [
    {"limit": 0}, {"limit": -5}, {"limit": True}, {"limit": "10"}, {"limit": MAX_SIM_ORDERS + 1},
    {"max_evaluations": 0}, {"max_evaluations": 200_001}, {"max_evaluations": True},
    {"top_n": -1}, {"top_n": 1001}, {"top_n": 2.5},
])
def test_bad_numeric_arguments_raise_value_error(world, kw):
    with pytest.raises(ValueError):
        world.svc.run(since=T0, draft_rules=DRAFT, **kw)


def test_since_and_until_must_be_datetimes(world):
    with pytest.raises(ValueError):
        world.svc.run(since="2026-11-20", draft_rules=DRAFT)
    with pytest.raises(ValueError):
        world.svc.run(since=T0, until="2026-11-21", draft_rules=DRAFT)


# --------------------------------------------------------------- window, limit, truncation
def test_window_is_half_open_and_naive_datetimes_are_utc(world):
    out = world.svc.run(since=T0.replace(tzinfo=None), until=(T0 + timedelta(hours=2)).replace(tzinfo=None),
                        draft_rules=DRAFT, include_orders=True)
    assert [o["order_id"] for o in out["orders"]] == [world.ids["A"], world.ids["B"]]   # C at +2h excluded
    assert out["window"] == {"since": T0.isoformat(), "until": (T0 + timedelta(hours=2)).isoformat(),
                             "limit": DEFAULT_SIM_ORDERS}


def test_empty_and_inverted_windows_give_a_zero_summary_not_an_error(world):
    for kw in ({"since": T0 + timedelta(days=30)}, {"since": T0, "until": T0 - timedelta(hours=1)}):
        out = world.svc.run(draft_rules=DRAFT, **kw)
        s = out["summary"]
        assert (s["orders"], s["total_delta"], s["baseline_total"], s["draft_total"]) == (0, 0, 0, 0)
        assert out["largest_changes"] == [] and out["truncated"] is False


def test_limit_truncates_in_created_at_order_and_flags_it(world):
    out = world.svc.run(since=T0, draft_rules=DRAFT, limit=2, include_orders=True)
    assert out["truncated"] is True and out["window"]["limit"] == 2
    assert [o["order_id"] for o in out["orders"]] == [world.ids["A"], world.ids["B"]]
    assert out["summary"]["orders"] == 2 and out["summary"]["total_delta"] == -300 + 100
    exact = world.svc.run(since=T0, draft_rules=DRAFT, limit=3)
    assert exact["truncated"] is False and exact["summary"]["orders"] == 3          # limit == matched: not truncated


def test_skipped_invalid_stored_carts_are_reported_not_fatal(world):
    with world.db.connection() as conn:
        conn.execute("UPDATE quotes SET cart = %s WHERE id = %s", (Jsonb({"lines": "garbage"}), world.ids["B"]))
    out = world.svc.run(since=T0, draft_rules=DRAFT)
    assert out["skipped_invalid"] == 1 and out["summary"]["orders"] == 2


# --------------------------------------------------------------- caps
def test_order_cap_is_enforced_at_the_service(db, world):
    small = SimulationService(db, world.cache, max_orders=3)
    assert small.run(since=T0, draft_rules=DRAFT, limit=3)["summary"]["orders"] == 3
    with pytest.raises(ValueError, match="<= 3"):
        small.run(since=T0, draft_rules=DRAFT, limit=4)
    assert 1 <= DEFAULT_SIM_ORDERS <= MAX_SIM_ORDERS


def test_default_limit_is_applied_when_none_given(world):
    assert world.svc.run(since=T0, draft_rules=DRAFT)["window"]["limit"] == DEFAULT_SIM_ORDERS


def test_cap_is_checked_before_the_database_is_touched(db, world):
    class Boom:
        def fetch(self, *a, **k):
            raise AssertionError("must not fetch when the request is over the cap")
    svc = SimulationService(db, world.cache, source=Boom(), max_orders=5)
    with pytest.raises(ValueError):
        svc.run(since=T0, draft_rules=DRAFT, limit=6)


# --------------------------------------------------------------- output shaping
def test_orders_only_when_requested_and_top_n_respected(world):
    assert "orders" not in world.svc.run(since=T0, draft_rules=DRAFT)
    assert world.svc.run(since=T0, draft_rules=DRAFT, top_n=0)["largest_changes"] == []
    top1 = world.svc.run(since=T0, draft_rules=DRAFT, top_n=1)["largest_changes"]
    assert [o["order_id"] for o in top1] == [world.ids["A"]]


def test_max_evaluations_is_passed_through_to_the_optimizer(world):
    """Greedy-is-wrong rules need more than one evaluation: a cap of 1 must be reported as not optimal."""
    rules = [{"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}, RULE_Y]
    capped = world.svc.run(since=T0, draft_rules=rules, max_evaluations=1)
    free = world.svc.run(since=T0, draft_rules=rules)
    assert free["summary"]["orders_not_optimal"] == 0
    assert capped["summary"]["orders_not_optimal"] > 0


def test_same_run_twice_is_identical(world):
    a = world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    b = world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    assert a == b


# --------------------------------------------------------------- one at a time per worker
def test_second_concurrent_run_gets_busy_and_the_gate_is_released_afterwards(world):
    entered, release = threading.Event(), threading.Event()
    real_fetch = world.svc.source.fetch

    def slow_fetch(*a, **k):
        entered.set()
        assert release.wait(10)
        return real_fetch(*a, **k)

    world.svc.source.fetch = slow_fetch
    first = {}
    t = threading.Thread(target=lambda: first.update(out=world.svc.run(since=T0, draft_rules=DRAFT)))
    t.start()
    try:
        assert entered.wait(10)
        with pytest.raises(SimulationBusy):
            world.svc.run(since=T0, draft_rules=DRAFT)
        with pytest.raises(SimulationBusy):                                  # also for a version run
            world.svc.run(since=T0, base_version=1)
        with pytest.raises(ValueError):                                      # bad input is still a 422, not busy
            world.svc.run(since=T0)
    finally:
        release.set()
        t.join(10)
    assert first["out"]["summary"]["orders"] == 3                            # the first run was unaffected
    world.svc.source.fetch = real_fetch
    assert world.svc.run(since=T0, draft_rules=DRAFT)["summary"]["orders"] == 3   # gate free again


def test_gate_is_released_when_the_run_fails(world):
    real_fetch = world.svc.source.fetch

    def failing(*a, **k):
        raise RuntimeError("db blip")

    world.svc.source.fetch = failing
    with pytest.raises(RuntimeError, match="db blip"):
        world.svc.run(since=T0, draft_rules=DRAFT)
    world.svc.source.fetch = real_fetch
    assert world.svc.run(since=T0, draft_rules=DRAFT)["summary"]["orders"] == 3


def test_separate_service_instances_do_not_share_a_gate(db, world):
    other = SimulationService(db, world.cache)
    assert world.svc._gate is not other._gate


# --------------------------------------------------------------- strictly read-only
def test_simulation_is_strictly_read_only(world):
    claimy = [{"id": "ONCE", "type": "once_per_30_days", "percent": 10}]       # a claim-bearing rule in the draft
    before = snapshot(world.db)
    cache_before = (world.cache.current(), dict(world.cache._compiled))
    world.svc.run(since=T0, draft_rules=DRAFT, include_orders=True)
    world.svc.run(since=T0, draft_rules=claimy, include_orders=True)
    world.svc.run(since=T0, base_version=1, limit=1)
    world.svc.run(since=T0, draft_rules=[])
    assert snapshot(world.db) == before                                         # quotes, rule_sets, pointer, claims
    assert world.cache.current() is cache_before[0] and world.cache._compiled == cache_before[1]


def test_unpublished_draft_never_becomes_a_version(world):
    world.svc.run(since=T0, draft_rules=DRAFT)
    assert world.cache.store.get(2) is None
    assert world.cache.store.get_active_version() == 1
