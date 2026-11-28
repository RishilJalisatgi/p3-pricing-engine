"""L2-C3: persisted quotes and replay (service level)."""
import threading
import uuid

import pytest

from app.engine.models import Cart
from app.engine.rules import parse_rules
from app.quotes import NoActiveRuleSet, QuoteService
from app.rulesets import RuleSetCache, RuleSetStore

pytestmark = pytest.mark.postgres

NOW = "2026-11-28T10:00:00Z"
RULE_X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
RULE_Y = {"id": "Y", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 40}
RULE_Z = {"id": "Z", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}


def cart(**kw) -> Cart:
    return Cart.model_validate({"priced_at": NOW, "lines": [
        {"sku": "shirt", "unit_price": 2000, "qty": 2}, {"sku": "cap", "unit_price": 1000}], **kw})


@pytest.fixture
def svc(db):
    cache = RuleSetCache(RuleSetStore(db), poll_ms=0)
    return QuoteService(db, cache), cache


def test_no_rule_set_published_is_a_clear_error(svc):
    s, _ = svc
    with pytest.raises(NoActiveRuleSet):
        s.create(cart())


def test_quote_records_the_version_it_used_and_round_trips(svc):
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))
    q = s.create(cart())
    assert q.rule_set_version == 1 and q.result["version"] == 1 and q.result["final_total"] == 3400   # the PDF example
    got = s.get(q.id)
    assert got.id == q.id and got.result == q.result and got.cart == cart() and got.rule_set_version == 1
    assert s.get(uuid.uuid4()) is None


def test_replay_matches_after_a_newer_version_is_published(svc):
    """PDF 'Version replay': priced under v1, marketing publishes v2, replay still uses v1."""
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))                  # "v12"
    q1 = s.create(cart())
    cache.publish(parse_rules([RULE_Z]))                          # "v13": a different outcome
    q2 = s.create(cart())
    assert (q1.result["final_total"], q2.result["final_total"]) == (3400, 4600) and q2.rule_set_version == 2
    r = s.replay(q1.id)
    assert r["match"] is True and r["rule_set_version"] == 1
    assert r["replayed"] == q1.result and r["stored_checksum"] == r["replayed_checksum"]
    assert s.replay(q2.id)["match"] is True and s.replay(uuid.uuid4()) is None


def test_replay_works_on_a_replica_that_never_saw_the_old_version(db, svc):
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))
    q = s.create(cart())
    cache.publish(parse_rules([RULE_Z]))
    other = QuoteService(db, RuleSetCache(RuleSetStore(db), poll_ms=0))      # cold cache = another replica
    assert other.replay(q.id)["match"] is True


def test_replay_preserves_the_search_cap_used_for_the_quote(svc):
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))
    q = s.create(cart(), max_evaluations=1)
    assert q.result["optimal"] is False
    assert s.get(q.id).max_evaluations == 1 and s.replay(q.id)["match"] is True


def test_replay_detects_a_tampered_stored_result(svc, db):
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))
    q = s.create(cart())
    with db.connection() as conn:
        conn.execute("UPDATE quotes SET result = jsonb_set(result, '{final_total}', '1') WHERE id = %s", (q.id,))
    r = s.replay(q.id)
    assert r["match"] is False and r["stored_checksum"] != r["replayed_checksum"]


def test_customer_data_and_utc_normalisation_survive_storage(svc):
    s, cache = svc
    cache.publish(parse_rules([{"id": "O", "type": "once_per_30_days", "percent": 10}]))
    c = cart(customer={"customer_id": "c1", "visits_this_month": 3, "redemptions": {"O": "2026-11-20T12:00:00+05:30"}})
    q = s.create(c)
    assert s.get(q.id).cart == c and s.replay(q.id)["match"] is True


def test_create_prices_without_db_and_stores_with_exactly_one_call(svc, db, monkeypatch):
    s, cache = svc
    cache.publish(parse_rules([RULE_X, RULE_Y]))
    calls = []
    real = db._pool.connection
    monkeypatch.setattr(db._pool, "connection", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    s.create(cart())
    assert len(calls) == 1                                        # the INSERT; pricing used the cache only


def test_stored_quote_line_discounts_sum_to_the_total_discount(svc):
    s, cache = svc
    cache.publish(parse_rules([RULE_Y, {"id": "T", "type": "order_threshold", "min_spend": 1000, "amount": 1001}]))
    q = s.create(cart()).result
    assert sum(l["discount"] for l in q["lines"]) == q["final_discount"]
    assert sum(l["payable"] for l in q["lines"]) == q["final_total"]


def test_quotes_across_a_mid_run_publish_never_mix_versions_and_all_replay(db):
    """Writers quote while a publisher keeps publishing; version v's rules are all named 'v<v>-...'."""
    def vrules(v):
        return parse_rules([{"id": f"v{v}-a", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10},
                            {"id": f"v{v}-b", "type": "fixed_discount", "target": {"sku": "cap"}, "amount": 100}])
    store = RuleSetStore(db)
    pub_cache = RuleSetCache(store, poll_ms=0)
    pub_cache.publish(vrules(1))
    replicas = [QuoteService(db, RuleSetCache(RuleSetStore(db), poll_ms=5)) for _ in range(2)]
    for r in replicas:
        r.cache.refresh()
        r.cache.start()
    ids, errors, stop = [], [], threading.Event()

    def publisher():
        for v in range(2, 12):
            pub_cache.publish(vrules(v))
            stop.wait(0.01)

    def quoter(svc, n):
        try:
            for _ in range(n):
                ids.append(svc.create(cart()))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    pt = threading.Thread(target=publisher)
    qts = [threading.Thread(target=quoter, args=(replicas[i % 2], 50)) for i in range(4)]    # 200 quotes
    pt.start(); [t.start() for t in qts]; [t.join() for t in qts]; stop.set(); pt.join()
    [r.cache.stop() for r in replicas]
    assert not errors and len(ids) == 200
    versions = {q.rule_set_version for q in ids}
    assert len(versions) > 1                                      # the publish really happened mid-run
    for q in ids:
        rule_ids = {a["rule"] for a in q.result["applied"]} | {x["rule"] for x in q.result["rejected"]}
        assert {r.split("-")[0] for r in rule_ids} == {f"v{q.rule_set_version}"}      # one version only
    for q in ids:
        assert replicas[0].replay(q.id)["match"] is True
