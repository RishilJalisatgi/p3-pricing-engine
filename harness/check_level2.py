"""Level 2 Definition-of-Done harness (L2-C6). Exit 0 = all checks pass, 1 = any failure.

Against two running replicas sharing one PostgreSQL (docker compose up, or two
uvicorn processes), this verifies, end to end over HTTP:

  1. mid-load publish: quotes created while a new rule-set version is published
     never mix versions (each quote's trace version == its recorded version),
     and both replicas converge on the new version;
  2. replay: 200 quotes created across both replicas all replay with
     match=true on the OTHER replica;
  3. redemption race: 200 concurrent redeems of the same once-per-30-days
     offer (one customer, split across both replicas) produce exactly 1 winner
     and 199 losers re-priced without the offer; the winner confirms cross-replica.

Usage (from the project root):
  python -m harness.check_level2
  python -m harness.check_level2 --quotes 200 --redeems 200 --base-url http://localhost:8000 --base-url http://localhost:8001
"""
import argparse
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from harness._common import (ONCE_RULES, catalogue_cart, catalogue_rules, http_json, once_cart,
                             publish_and_wait)


class Report:
    def __init__(self):
        self.failures: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))
        if not ok:
            self.failures.append(name)
        return ok


def create_quote(url: str, cart: dict):
    status, body = http_json("POST", f"{url}/quotes", {"cart": cart})
    if status != 201:
        raise RuntimeError(f"POST {url}/quotes -> {status} {body}")
    return body


def phase_mid_load_publish(rep: Report, base_urls: list[str], load_seconds: float) -> None:
    v0 = publish_and_wait(base_urls, catalogue_rules(0), "dod phase 1 v0")
    seen: list[dict] = []
    errors: list[str] = []
    stop = threading.Event()
    lock = threading.Lock()

    def worker(idx: int):
        url = base_urls[idx % len(base_urls)]
        while not stop.is_set():
            try:
                q = create_quote(url, catalogue_cart())
                with lock:
                    seen.append(q)
            except Exception as exc:
                with lock:
                    errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    time.sleep(load_seconds)
    status, body = http_json("POST", f"{base_urls[0]}/rule-sets",
                             {"rules": catalogue_rules(1), "note": "dod phase 1 v1 (mid-load)"})
    v1 = body.get("version") if status == 201 else None
    time.sleep(load_seconds)
    stop.set()
    for t in threads:
        t.join()

    rep.check("mid-load publish accepted", v1 is not None and v1 > v0, f"v{v0} -> v{v1}")
    rep.check("no quote errors during load", not errors, f"{len(seen)} quotes, errors={errors[:2]}")
    versions = {q["rule_set_version"] for q in seen}
    rep.check("quotes only ever used v0 or the mid-load v1", versions <= {v0, v1},
              f"observed {sorted(versions)}")
    rep.check("mid-load version actually used under load", v1 in versions)
    mixed = [q["quote_id"] for q in seen if q["version"] != q["rule_set_version"]]
    rep.check("no quote mixes versions (trace version == recorded version)", not mixed,
              f"{len(mixed)} mixed")
    if seen:  # stored copy read on the other replica equals what was returned at creation
        q = seen[0]
        other = base_urls[1] if len(base_urls) > 1 else base_urls[0]
        status, stored = http_json("GET", f"{other}/quotes/{q['quote_id']}")
        rep.check("stored quote identical on the other replica",
                  status == 200 and stored == q)
    if v1 is not None:
        from harness._common import wait_active
        rep.check("both replicas converged on v1",
                  all(wait_active(u, v1, timeout=10) for u in base_urls))


def phase_replay(rep: Report, base_urls: list[str], n: int) -> None:
    other = lambda i: base_urls[(i + 1) % len(base_urls)]  # noqa: E731 - replay on the other replica
    with ThreadPoolExecutor(max_workers=32) as pool:
        created = list(pool.map(lambda i: create_quote(base_urls[i % len(base_urls)], catalogue_cart()),
                                range(n)))

    def replay(pair):
        i, q = pair
        status, body = http_json("GET", f"{other(i)}/quotes/{q['quote_id']}/replay")
        return status == 200 and body.get("match") is True

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(replay, enumerate(created)))
    rep.check(f"replay of {n} quotes on the other replica", all(results),
              f"{sum(results)}/{n} match=true")


def phase_redeem_race(rep: Report, base_urls: list[str], n: int) -> None:
    publish_and_wait(base_urls, ONCE_RULES, "dod phase 3 once-per-30-days")
    customer = f"race-{uuid.uuid4().hex[:12]}"
    with ThreadPoolExecutor(max_workers=32) as pool:
        created = list(pool.map(
            lambda i: create_quote(base_urls[i % len(base_urls)], once_cart(customer)), range(n)))
    priced_ok = all(
        q["final_total"] == 1600 and any(a["rule"] == "O1" for a in q["applied"]) for q in created)
    rep.check(f"{n} race quotes all priced WITH the offer (1600)", priced_ok)

    barrier = threading.Barrier(n)

    def redeem(pair):
        i, q = pair
        barrier.wait(timeout=60)
        status, body = http_json("POST", f"{base_urls[i % len(base_urls)]}/quotes/{q['quote_id']}/redeem", {})
        if status != 200:
            raise RuntimeError(f"redeem -> {status} {body}")
        return body

    with ThreadPoolExecutor(max_workers=n) as pool:
        outcomes = list(pool.map(redeem, enumerate(created)))
    winners = [o for o in outcomes if o["redeemed"]]
    losers = [o for o in outcomes if not o["redeemed"]]
    rep.check("exactly 1 winner in the redemption race", len(winners) == 1,
              f"winners={len(winners)} losers={len(losers)}")
    rep.check("all losers re-priced without the offer (2000, O1 lost)",
              len(losers) == n - 1 and all(
                  o["final_total"] == 2000 and o["lost_rules"] == ["O1"] for o in losers))
    if len(winners) == 1:
        winner = winners[0]
        idx = next(i for i, o in enumerate(outcomes) if o["redeemed"])
        other = base_urls[(idx + 1) % len(base_urls)]
        status, body = http_json("POST", f"{other}/quotes/{winner['quote_id']}/confirm")
        rep.check("winner confirms on the other replica",
                  status == 200 and body.get("status") == "confirmed" and body.get("rules") == ["O1"],
                  f"{status} {body}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", action="append",
                    help="replica base URL (repeatable); default http://localhost:8000 and :8001")
    ap.add_argument("--quotes", type=int, default=200)
    ap.add_argument("--redeems", type=int, default=200)
    ap.add_argument("--load-seconds", type=float, default=2.0, help="load duration before/after mid-load publish")
    args = ap.parse_args(argv)
    base_urls = args.base_url or ["http://localhost:8000", "http://localhost:8001"]
    rep = Report()

    for url in base_urls:
        status, _ = http_json("GET", f"{url}/ready", timeout=5)
        if not rep.check(f"{url} ready", status == 200, f"status {status}"):
            print("LEVEL2 DOD FAILED (replicas not ready)")
            return 1

    phase_mid_load_publish(rep, base_urls, args.load_seconds)
    phase_replay(rep, base_urls, args.quotes)
    phase_redeem_race(rep, base_urls, args.redeems)

    print("LEVEL2 DOD " + ("FAILED: " + ", ".join(rep.failures) if rep.failures else "OK"))
    return 1 if rep.failures else 0


if __name__ == "__main__":
    sys.exit(main())
