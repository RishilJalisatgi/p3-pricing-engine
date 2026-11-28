"""L3-C3: historical order source (stored quotes in a time window) + migration 4. Needs PostgreSQL."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

from app.db import Database
from app.engine.models import Cart
from app.engine.rules import parse_rules
from app.engine.simulate import SimOrder, simulate
from app.migrations import MIGRATIONS
from app.orders import OrderSource
from app.quotes import QuoteService
from app.rulesets import RuleSetCache, RuleSetStore

pytestmark = pytest.mark.postgres

T0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
RULE_Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
RULE_P = {"id": "P", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100}


def cart_dict(price=2000):
    return {"priced_at": "2026-11-28T10:00:00Z",
            "lines": [{"sku": "shirt", "unit_price": price, "qty": 2}, {"sku": "cap", "unit_price": 1000}]}


@pytest.fixture
def seeded(db):
    """Rule set v1 plus a helper that inserts a quote row with an explicit created_at."""
    RuleSetCache(RuleSetStore(db), poll_ms=0).publish(parse_rules([RULE_Y, RULE_P]))

    def add(created_at, *, qid=None, cart=None, total=3000, applied=("Y",), raw_cart=None):
        qid = qid or uuid.uuid4()
        result = {"final_total": total, "applied": [{"rule": r, "kind": "unit", "units": [], "saving": 1} for r in applied]}
        with db.connection() as conn:
            conn.execute(
                "INSERT INTO quotes (id, rule_set_version, cart, max_evaluations, result, final_total, created_at) "
                "VALUES (%s, 1, %s, 50000, %s, %s, %s)",
                (qid, Jsonb(raw_cart if raw_cart is not None else (cart or cart_dict())), Jsonb(result), total, created_at))
        return str(qid)
    return add


def test_migration_4_creates_a_brin_index_and_is_idempotent(fresh_db_url):
    d = Database(fresh_db_url, min_size=1, max_size=2, connect_timeout=5)
    d.open()
    try:
        assert d.migrate() == [m.version for m in MIGRATIONS] and 4 in [m.version for m in MIGRATIONS]
        assert d.migrate() == []
        with d.connection() as conn:
            row = conn.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'quotes_created_at_brin'").fetchone()
        assert row is not None and "USING brin (created_at)" in row["indexdef"]
    finally:
        d.close()


def test_migration_4_applies_on_a_database_already_at_version_3(fresh_db_url):
    d = Database(fresh_db_url, min_size=1, max_size=2, connect_timeout=5)
    d.open()
    try:
        assert d.migrate(MIGRATIONS[:3]) == [1, 2, 3]       # an existing Level 2 database
        assert d.migrate() == [4]                           # only the new migration runs
    finally:
        d.close()


def test_window_is_half_open_and_ordered_by_created_at_then_id(db, seeded):
    ids = {n: seeded(T0 + timedelta(hours=h)) for n, h in [("before", -1), ("start", 0), ("mid", 1), ("end", 2), ("after", 3)]}
    src = OrderSource(db)
    batch = src.fetch(T0, T0 + timedelta(hours=2))
    assert [o.order_id for o in batch.orders] == [ids["start"], ids["mid"]]   # since inclusive, until exclusive
    assert batch.truncated is False and batch.skipped_invalid == 0
    open_ended = src.fetch(T0 + timedelta(hours=1))
    assert [o.order_id for o in open_ended.orders] == [ids["mid"], ids["end"], ids["after"]]


def test_equal_created_at_is_ordered_by_id(db, seeded):
    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    seeded(T0, qid=b)
    seeded(T0, qid=a)
    assert [o.order_id for o in OrderSource(db).fetch(T0).orders] == [str(a), str(b)]


def test_limit_truncates_deterministically_and_reports_it(db, seeded):
    ids = [seeded(T0 + timedelta(minutes=i)) for i in range(5)]
    src = OrderSource(db)
    b = src.fetch(T0, limit=3)
    assert [o.order_id for o in b.orders] == ids[:3] and b.truncated is True
    exact = src.fetch(T0, limit=5)
    assert len(exact.orders) == 5 and exact.truncated is False       # exactly `limit` rows is NOT truncated
    assert src.fetch(T0, limit=1).orders[0].order_id == ids[0]
    for bad in (0, -1, True, 1.5, None):
        with pytest.raises(ValueError):
            src.fetch(T0, limit=bad)


def test_empty_and_inverted_windows(db, seeded):
    seeded(T0)
    src = OrderSource(db)
    assert src.fetch(T0 + timedelta(days=1)).orders == ()
    assert src.fetch(T0, T0).orders == () and src.fetch(T0 + timedelta(hours=1), T0).orders == ()


def test_naive_datetimes_are_utc(db, seeded):
    qid = seeded(T0)
    assert [o.order_id for o in OrderSource(db).fetch(T0.replace(tzinfo=None), (T0 + timedelta(hours=1)).replace(tzinfo=None)).orders] == [qid]
    ist = timezone(timedelta(hours=5, minutes=30))
    assert OrderSource(db).fetch(T0.astimezone(ist)).orders[0].order_id == qid   # same instant, other offset


def test_baseline_fields_map_from_the_stored_quote(db, seeded):
    seeded(T0, cart=cart_dict(1500), total=2345, applied=("P", "Y", "P"))          # duplicate rule ids collapse
    seeded(T0 + timedelta(minutes=1), total=4000, applied=())
    a, b = OrderSource(db).fetch(T0).orders
    assert isinstance(a, SimOrder) and isinstance(a.cart, Cart)
    assert (a.baseline_total, a.baseline_rules) == (2345, ("P", "Y"))
    assert a.cart.lines[0].unit_price == 1500 and a.cart.lines[0].qty == 2
    assert (b.baseline_total, b.baseline_rules) == (4000, ())


def test_unreadable_stored_carts_are_skipped_and_counted_not_fatal(db, seeded):
    good = seeded(T0)
    seeded(T0 + timedelta(minutes=1), raw_cart={"lines": "nonsense"})
    batch = OrderSource(db).fetch(T0)
    assert [o.order_id for o in batch.orders] == [good] and batch.skipped_invalid == 1


def test_source_is_read_only(db, seeded):
    seeded(T0)
    def counts():
        with db.connection() as conn:
            return [conn.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"]
                    for t in ("quotes", "offer_claims", "rule_sets")]
    before = counts()
    OrderSource(db).fetch(T0)
    assert counts() == before


def test_real_quotes_round_trip_into_a_zero_delta_simulation(db):
    """Quotes created by the real service, simulated under the same rules, must show no change."""
    cache = RuleSetCache(RuleSetStore(db), poll_ms=0)
    compiled = cache.publish(parse_rules([RULE_Y, RULE_P]))
    svc = QuoteService(db, cache)
    for price in (2000, 1500, 3000):
        svc.create(Cart.model_validate(cart_dict(price)))
    since = datetime.now(timezone.utc) - timedelta(minutes=5)
    batch = OrderSource(db).fetch(since)
    assert len(batch.orders) == 3
    res = simulate(batch.orders, compiled.rules, prepared=compiled.prepared)
    assert res.summary.total_delta == 0 and res.summary.orders_changed == 0 and res.summary.orders_compared == 3
    # and a different draft produces a delta that matches an independent hand calculation:
    # draft = no rules -> every order costs its list price (2*price + 1000)
    none = simulate(batch.orders, parse_rules([]))
    assert [o.draft_total for o in none.outcomes] == [2 * p + 1000 for p in (2000, 1500, 3000)]
    assert all(o.delta > 0 for o in none.outcomes)


def test_window_query_uses_the_brin_index_on_a_large_table(db, seeded):
    """Sanity: the planner can use the index (forced here because a tiny table would seq-scan)."""
    for i in range(200):
        seeded(T0 + timedelta(seconds=i))
    with db.connection() as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
            "EXPLAIN SELECT id FROM quotes WHERE created_at >= %s AND created_at < %s", (T0, T0 + timedelta(hours=1))))
    assert "quotes_created_at_brin" in plan
