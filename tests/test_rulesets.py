"""L2-C2: versioned rule sets - store (atomic publish), compiled cache, never waiting on the DB."""
import glob
import json
import threading
import time

import psycopg
import pytest

from app.db import Database
from app.engine.rules import parse_rules
from app.rulesets import (CompiledRuleSet, RuleSetCache, RuleSetIntegrityError, RuleSetStore,
                          checksum_of, dump_rules)

pytestmark = pytest.mark.postgres


def tagged(version_tag: int, n: int = 3) -> list:
    """`n` rules that all carry the same tag in their id, so a mixed read is detectable."""
    return parse_rules([
        {"id": f"v{version_tag}-r{i}", "type": "percentage_discount", "target": {"sku": f"sku{i}"}, "percent": 10}
        for i in range(n)
    ])


@pytest.fixture
def store(db):
    return RuleSetStore(db)


# ---------------------------------------------------------------- 2a: store
def test_versions_increase_and_pointer_follows(store):
    assert store.get_active() is None and store.get_active_version() is None
    got = [store.publish(tagged(i)).version for i in (1, 2, 3)]
    assert got == [1, 2, 3]
    assert store.get_active_version() == 3
    active = store.get_active()
    assert active.version == 3 and active.activated_at is not None
    assert store.get(1).version == 1 and store.get(99) is None


def test_old_versions_stay_readable_and_unchanged(store):
    first = store.publish(tagged(1), note="first")
    store.publish(tagged(2))
    again = store.get(1)
    assert again.rules == first.rules and again.checksum == first.checksum and again.note == "first"


def test_empty_rule_set_is_publishable(store):
    s = store.publish([])
    assert s.version == 1 and store.get(1).rules == []


def test_publish_is_all_or_nothing(store, monkeypatch):
    store.publish(tagged(1))

    def boom(conn, version):
        raise RuntimeError("crash between insert and pointer move")

    monkeypatch.setattr(RuleSetStore, "_move_pointer", staticmethod(boom))
    with pytest.raises(RuntimeError):
        store.publish(tagged(2))
    monkeypatch.undo()
    assert store.get(2) is None                      # the inserted row was rolled back too
    assert store.get_active_version() == 1
    assert store.publish(tagged(2)).version == 2     # and the next publish reuses the number cleanly


def test_readers_never_see_a_mixed_version_during_publishes(store):
    store.publish(tagged(1, n=1 % 7 + 1))               # every version v has v % 7 + 1 rules tagged "v<v>"
    stop, bad, seen = threading.Event(), [], set()

    def reader():
        while not stop.is_set():
            a = store.get_active()
            seen.add(a.version)
            tags = {r["id"].split("-")[0] for r in a.rules}
            if tags != {f"v{a.version}"} or len(a.rules) != a.version % 7 + 1:
                bad.append((a.version, sorted(tags)))

    def publish_all():
        for v in range(2, 41):
            store.publish(tagged(v, n=v % 7 + 1))

    threads = [threading.Thread(target=reader) for _ in range(3)]
    [t.start() for t in threads]
    publish_all()
    stop.set()
    [t.join() for t in threads]
    assert not bad, bad[:3]
    assert len(seen) > 1 and store.get_active_version() == 40


def test_two_replicas_publishing_concurrently_get_distinct_versions(fresh_db_url):
    dbs = [Database(fresh_db_url, connect_timeout=5) for _ in range(2)]
    dbs[0].open()
    dbs[0].migrate()
    dbs[1].open()
    stores = [RuleSetStore(d) for d in dbs]
    versions, errors, barrier = [], [], threading.Barrier(2)

    def run(i):
        try:
            barrier.wait()
            for k in range(15):
                versions.append(stores[i].publish(tagged(i * 100 + k)).version)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    ts = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    try:
        assert not errors
        assert sorted(versions) == list(range(1, 31))             # no duplicates, no gaps
        assert stores[0].get_active_version() == 30               # pointer ended on the last version
        with dbs[0].connection() as conn:
            assert conn.execute("SELECT count(*) AS n FROM rule_sets").fetchone()["n"] == 30
    finally:
        [d.close() for d in dbs]


def test_stored_rules_round_trip_for_every_golden_rule(store):
    """Replay relies on parse(stored(parse(x))) == parse(x) for all rule types."""
    seen_types = set()
    for path in glob.glob("tests/golden/*.json"):
        for case in json.load(open(path)):
            rules = parse_rules(case["rules"])
            seen_types |= {r.type for r in rules}
            v = store.publish(rules).version
            assert tuple(CompiledRuleSet.from_stored(store.get(v)).rules) == tuple(rules), case["id"]
    assert seen_types == {"percentage_discount", "fixed_discount", "buy_x_get_y", "bundle_price",
                          "order_threshold", "nth_visit", "once_per_30_days"}


def test_tampered_rules_are_detected_on_load(store, db):
    v = store.publish(tagged(1)).version
    with db.connection() as conn:
        conn.execute("UPDATE rule_sets SET rules = '[]' WHERE version = %s", (v,))
    with pytest.raises(RuleSetIntegrityError):
        CompiledRuleSet.from_stored(store.get(v))


def test_checksum_is_canonical():
    a = [{"b": 1, "a": 2}]
    b = [{"a": 2, "b": 1}]
    assert checksum_of(a) == checksum_of(b) != checksum_of([{"a": 2, "b": 2}])
    assert dump_rules(tagged(1))[0]["priority"] == 0                  # defaults are stored explicitly


# ---------------------------------------------------------------- 2b: cache
def test_cache_serves_old_version_until_refresh_then_new(db):
    a = RuleSetCache(RuleSetStore(db), poll_ms=0)       # "replica A": publishes
    b = RuleSetCache(RuleSetStore(db), poll_ms=0)       # "replica B": polls manually
    assert b.current() is None and b.refresh() is None  # nothing published yet
    assert a.publish(tagged(1)).version == 1
    assert a.current().version == 1                     # publisher adopts immediately
    assert b.current() is None                          # B has not polled yet
    assert b.refresh().version == 1
    a.publish(tagged(2))
    assert b.current().version == 1                     # still the old, internally consistent set
    assert b.refresh().version == 2 and b.current().version == 2


def test_background_thread_adopts_a_publish_from_another_replica(db):
    a = RuleSetCache(RuleSetStore(db), poll_ms=0)
    b = RuleSetCache(RuleSetStore(db), poll_ms=20)
    b.start()
    try:
        a.publish(tagged(1))
        deadline = time.time() + 3
        while b.current() is None and time.time() < deadline:
            time.sleep(0.01)
        assert b.current() is not None and b.current().version == 1
    finally:
        b.stop()


def test_cache_never_moves_backwards(db):
    c = RuleSetCache(RuleSetStore(db), poll_ms=0)
    c.publish(tagged(1))
    v2 = c.publish(tagged(2))
    old = c.get(1)
    c._advance(old)                                     # a late poll that saw the old pointer
    assert c.current() is v2


def test_current_and_cached_get_make_zero_database_calls(db, monkeypatch):
    c = RuleSetCache(RuleSetStore(db), poll_ms=0)
    c.publish(tagged(1))
    c.publish(tagged(2))

    def no_db(*a, **k):
        raise AssertionError("pricing path touched the database")

    monkeypatch.setattr(db._pool, "connection", no_db)
    assert c.current().version == 2
    assert c.get(1).version == 1 and c.get(2).version == 2         # cached versions need no DB either


def test_poll_failures_keep_serving_the_cached_version(db, monkeypatch):
    c = RuleSetCache(RuleSetStore(db), poll_ms=10)
    c.publish(tagged(1))
    c.start()
    try:
        monkeypatch.setattr(db._pool, "connection", lambda *a, **k: (_ for _ in ()).throw(psycopg.OperationalError("down")))
        time.sleep(0.15)                                           # several failing polls
        assert c.current().version == 1                            # still serving, thread still alive
        assert c._thread.is_alive()
    finally:
        monkeypatch.undo()
        c.stop()


def test_cache_get_loads_unknown_version_once_from_db(db):
    a = RuleSetCache(RuleSetStore(db), poll_ms=0)
    a.publish(tagged(1))
    a.publish(tagged(2))
    fresh = RuleSetCache(RuleSetStore(db), poll_ms=0)
    got = fresh.get(1)                                             # e.g. replay of an old quote
    assert got.version == 1 and fresh.get(1) is got and fresh.get(42) is None
    assert fresh.current() is None                                 # get() does not change the active set
