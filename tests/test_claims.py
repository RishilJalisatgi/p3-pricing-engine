"""L2-C4: once-per-30-days claims across replicas (atomic reserve, TTL, confirm/release, loser re-pricing)."""
from datetime import datetime, timedelta, timezone
import threading
import time
import uuid

import pytest

from app.claims import ClaimConflict, ClaimService
from app.db import Database
from app.engine.models import Cart
from app.engine.rules import parse_rules
from app.quotes import QuoteService
from app.rulesets import RuleSetCache, RuleSetStore

pytestmark = pytest.mark.postgres

NOW = "2026-11-28T10:00:00Z"
RULE_O1 = {"id": "O1", "type": "once_per_30_days", "target": {"sku": "shirt"}, "percent": 20}
RULE_O2 = {"id": "O2", "type": "once_per_30_days", "target": {"sku": "cap"}, "percent": 25}
RULE_P1 = {"id": "P1", "type": "percentage_discount", "target": {"sku": "shirt"}, "percent": 10}


def cust_cart(customer_id: str = "c1", *, priced_at: str = NOW, lines=None, redemptions=None) -> Cart:
    if lines is None:
        lines = [{"sku": "shirt", "unit_price": 2000, "qty": 2}]
    customer = {"customer_id": customer_id}
    if redemptions is not None:
        customer["redemptions"] = redemptions
    return Cart.model_validate({"priced_at": priced_at, "customer": customer, "lines": lines})


@pytest.fixture
def env(db):
    cache = RuleSetCache(RuleSetStore(db), poll_ms=0)
    claims = ClaimService(db, default_ttl_seconds=60.0)
    quotes = QuoteService(db, cache, claims)
    return quotes, claims, cache


def test_quoting_is_read_only_and_merges_db_history_for_replay(env, db):
    quotes, claims, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_P1]))

    # Two quotes before anyone redeems: both see O1 eligible; offer_claims stays empty.
    q1 = quotes.create(cust_cart("c1"))
    q2 = quotes.create(cust_cart("c1"))
    assert q1.result["final_total"] == 3200 and q2.result["final_total"] == 3200
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM offer_claims").fetchone()["n"] == 0

    # q1 redeems and confirms; a later quote q3 sees DB history BEFORE pricing and stores merged cart.
    out = quotes.redeem(q1.id)
    assert out.redeemed is True and out.claimed_rules == ["O1"]
    quotes.confirm(q1.id)

    q3 = quotes.create(cust_cart("c1"))
    assert q3.result["final_total"] == 3600
    rej = {r["rule"]: r for r in q3.result["rejected"]}
    assert rej["O1"]["reason"] == "ineligible" and "already_redeemed_" in rej["O1"]["detail"]
    assert "O1" in q3.cart.customer.redemptions

    # Even if the claim row is later removed/expired, q3's replay still uses the stored merged cart.
    with db.connection() as conn:
        conn.execute("DELETE FROM offer_claims")
    assert quotes.replay(q3.id)["match"] is True


def test_200_concurrent_redeems_across_two_replicas_exactly_one_wins(fresh_db_url):
    """200 concurrent redemptions for one customer across two separate DB pools/caches/services."""
    dbs = [Database(fresh_db_url, min_size=2, max_size=12, connect_timeout=5) for _ in range(2)]
    dbs[0].open()
    dbs[0].migrate()
    dbs[1].open()
    try:
        caches = [RuleSetCache(RuleSetStore(d), poll_ms=0) for d in dbs]
        caches[0].publish(parse_rules([RULE_O1, RULE_P1]))
        caches[1].refresh()
        replicas = [QuoteService(dbs[i], caches[i], ClaimService(dbs[i])) for i in range(2)]

        # Create 200 quotes across both replicas (quoting is read-only so all 200 get O1).
        created = [replicas[i % 2].create(cust_cart("hot-customer")) for i in range(200)]
        assert all(q.result["final_total"] == 3200 for q in created)

        outcomes, errors = [], []
        lock = threading.Lock()
        barrier = threading.Barrier(200)

        def worker(i: int):
            try:
                barrier.wait(timeout=10)
                res = replicas[i % 2].redeem(created[i].id)
                with lock:
                    outcomes.append((created[i].id, res))
            except Exception as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(200)]
        [t.start() for t in threads]
        [t.join(timeout=30) for t in threads]

        assert not errors and len(outcomes) == 200
        winners = [o for o in outcomes if o[1].redeemed]
        losers = [o for o in outcomes if not o[1].redeemed]
        assert len(winners) == 1 and len(losers) == 199

        win_orig_id, win = winners[0]
        assert win.quote.id == win_orig_id
        assert win.quote.result["final_total"] == 3200
        assert win.claimed_rules == ["O1"]

        for orig_id, lose in losers:
            assert lose.quote.id != orig_id
            assert lose.lost_rules == ["O1"] and lose.claimed_rules == []
            assert lose.quote.result["final_total"] == 3600
            assert lose.quote.result["applied"][0]["rule"] == "P1"
            rej = {r["rule"]: r for r in lose.quote.result["rejected"]}
            assert rej["O1"]["reason"] == "ineligible"
            assert "already_redeemed_" in rej["O1"]["detail"]

        # Spot-check replay on the opposite replica for winner and losers.
        assert replicas[1].replay(win.quote.id)["match"] is True
        for _, lose in losers[:20]:
            assert replicas[1].replay(lose.quote.id)["match"] is True
    finally:
        [d.close() for d in dbs]


def test_abandoned_reservation_frees_itself_after_ttl(env):
    quotes, claims, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_P1]))

    q1 = quotes.create(cust_cart("c1"))
    q2 = quotes.create(cust_cart("c1"))
    q3 = quotes.create(cust_cart("c1"))

    assert quotes.redeem(q1.id, ttl_seconds=0.1).redeemed is True
    assert "O1" in claims.history("c1")
    # While reservation is live, q2 loses and is re-priced without O1.
    lose = quotes.redeem(q2.id)
    assert lose.redeemed is False and lose.quote.result["final_total"] == 3600

    # Wait past TTL without calling any release endpoint: q1 is abandoned and expires on DB clock.
    time.sleep(0.18)
    assert "O1" not in claims.history("c1")
    with pytest.raises(ClaimConflict):
        quotes.confirm(q1.id)

    win = quotes.redeem(q3.id)
    assert win.redeemed is True and win.quote.id == q3.id and win.quote.result["final_total"] == 3200


def test_confirmed_claim_blocks_until_window_passes_on_db_clock(env, db):
    quotes, claims, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_P1]))

    q1 = quotes.create(cust_cart("c1"))
    assert quotes.redeem(q1.id).redeemed is True
    assert quotes.confirm(q1.id)["status"] == "confirmed"

    # Back-date to 29 days 23 hours ago: still inside 30-day window.
    with db.connection() as conn:
        conn.execute(
            "UPDATE offer_claims SET claimed_at = clock_timestamp() - interval '29 days 23 hours' "
            "WHERE customer_id = 'c1'"
        )
    q2 = quotes.create(cust_cart("c1", priced_at=datetime.now(timezone.utc).isoformat()))
    # Note: q2 already saw the 29d23h history at quote time; also test direct reserve() at DB level.
    assert q2.result["final_total"] == 3600
    assert claims.reserve("c1", "O1", 30, 60.0, uuid.uuid4()) is None

    # Back-date to 30 days 1 minute ago: window has elapsed on DB clock -> eligible and claimable!
    with db.connection() as conn:
        conn.execute(
            "UPDATE offer_claims SET claimed_at = clock_timestamp() - interval '30 days 1 minute' "
            "WHERE customer_id = 'c1'"
        )
    now_iso = datetime.now(timezone.utc).isoformat()
    q3 = quotes.create(cust_cart("c1", priced_at=now_iso))
    assert q3.result["final_total"] == 3200
    assert quotes.redeem(q3.id).redeemed is True


def test_release_frees_reservation_immediately_and_confirmed_cannot_release(env):
    quotes, claims, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_P1]))

    q1 = quotes.create(cust_cart("c1"))
    q2 = quotes.create(cust_cart("c1"))
    assert quotes.redeem(q1.id, ttl_seconds=300).redeemed is True
    assert quotes.release(q1.id) == {"quote_id": q1.id, "status": "released", "rules": ["O1"]}
    assert "O1" not in claims.history("c1")

    # Immediately claimable by q2.
    assert quotes.redeem(q2.id).redeemed is True
    assert quotes.confirm(q2.id) == {"quote_id": q2.id, "status": "confirmed", "rules": ["O1"]}
    with pytest.raises(ClaimConflict):
        quotes.release(q2.id)


def test_multi_rule_redeem_is_all_or_nothing(env, db):
    quotes, claims, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_O2]))

    # Another order claims O2 only (cap-only cart).
    q_cap = quotes.create(cust_cart("c1", lines=[{"sku": "cap", "unit_price": 1000, "qty": 1}]))
    assert quotes.redeem(q_cap.id).claimed_rules == ["O2"]

    # Cart with shirt + cap applies both O1 and O2 at quote time.
    q_both = quotes.create(cust_cart(
        "c1",
        lines=[{"sku": "shirt", "unit_price": 2000, "qty": 1}, {"sku": "cap", "unit_price": 1000, "qty": 1}],
    ))
    # Wait: q_both ran create() after q_cap reserved O2, so q_both already saw O2 in DB history!
    # To test race where BOTH quoted before O2 was claimed, create q_both BEFORE q_cap redeems:
    quotes.release(q_cap.id)
    q_both = quotes.create(cust_cart(
        "c1",
        lines=[{"sku": "shirt", "unit_price": 2000, "qty": 1}, {"sku": "cap", "unit_price": 1000, "qty": 1}],
    ))
    assert {a["rule"] for a in q_both.result["applied"]} == {"O1", "O2"}

    # Now q_cap claims O2 first.
    assert quotes.redeem(q_cap.id).redeemed is True

    # q_both tries to redeem [O1, O2]: O2 fails, so O1 MUST NOT be left reserved.
    res = quotes.redeem(q_both.id)
    assert res.redeemed is False
    assert res.lost_rules == ["O2"]
    assert res.claimed_rules == []
    assert [a["rule"] for a in res.quote.result["applied"]] == ["O1"]
    assert res.quote.result["rejected"][0]["rule"] == "O2"
    assert res.quote.result["rejected"][0]["reason"] == "ineligible"

    # Confirm O1 is still free in the DB and can be claimed by a shirt-only quote.
    assert "O1" not in claims.history("c1")
    q_shirt = quotes.create(cust_cart("c1"))
    assert quotes.redeem(q_shirt.id).claimed_rules == ["O1"]


def test_different_customers_never_block_each_other(env):
    quotes, _, cache = env
    cache.publish(parse_rules([RULE_O1]))
    qa = quotes.create(cust_cart("alice"))
    qb = quotes.create(cust_cart("bob"))
    assert quotes.redeem(qa.id).redeemed is True
    quotes.confirm(qa.id)
    assert quotes.redeem(qb.id).redeemed is True


def test_idempotent_redeem_and_confirm_and_quote_without_once_rules(env):
    quotes, _, cache = env
    cache.publish(parse_rules([RULE_O1, RULE_P1]))
    q = quotes.create(cust_cart("c1"))

    r1 = quotes.redeem(q.id)
    r2 = quotes.redeem(q.id)
    assert r1.redeemed is True and r2.redeemed is True and r1.quote.id == r2.quote.id == q.id
    assert quotes.confirm(q.id)["status"] == "confirmed"
    assert quotes.confirm(q.id)["status"] == "confirmed"
    assert quotes.redeem(q.id).redeemed is True

    # Quote with no once_per_30_days rule applied (e.g. anonymous cart)
    anon = quotes.create(Cart.model_validate({"priced_at": NOW, "lines": [{"sku": "shirt", "unit_price": 2000, "qty": 1}]}))
    ar = quotes.redeem(anon.id)
    assert ar.redeemed is True and ar.claimed_rules == [] and ar.expires_at is None
    assert quotes.confirm(anon.id) == {"quote_id": anon.id, "status": "confirmed", "rules": []}
    assert quotes.release(anon.id) == {"quote_id": anon.id, "status": "released", "rules": []}
