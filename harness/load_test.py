"""Load test (Level 2 / C6): p95 latency at a target request rate.

Publishes a 500-rule catalogue, then drives POST /quotes (30-line carts) at a
target RPS split across the given replicas, rate-limited open-loop, and
reports achieved throughput and p50/p95/p99 latency honestly.

Usage (from the project root, replicas already running, e.g. docker compose up):
  python -m harness.load_test                              # 200 RPS, 20 s, :8000+:8001
  python -m harness.load_test --rps 200 --duration 30 --concurrency 64
  python -m harness.load_test --profile                    # also cProfile one in-process quote

Exit code 0 = no errors, achieved >= 95% of target RPS and p95 < 50 ms; 1 otherwise.
The numbers are whatever this machine produces - if it misses, run --profile and
see README.md ("Verified results") for the measured numbers and profile.
"""
import argparse
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from harness._common import catalogue_cart, catalogue_rules, http_json, percentile, publish_and_wait

P95_TARGET_MS = 50.0


class RateLimiter:
    """Global open-loop limiter: hands out start slots at the target rate.

    If workers fall behind, slots do not burst to catch up (next slot is
    max(now, previous slot + interval)), so latencies stay honest.
    """

    def __init__(self, rps: float):
        self.interval = 1.0 / rps
        self._next = time.perf_counter()
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.perf_counter()
            slot = max(now, self._next)
            self._next = slot + self.interval
        if slot > now:
            time.sleep(slot - now)


def run_load(base_urls: list[str], rps: float, duration: float, concurrency: int) -> dict:
    limiter = RateLimiter(rps)
    stop = threading.Event()
    lock = threading.Lock()
    latencies: list[float] = []
    errors: list[str] = []
    per_replica = {u: 0 for u in base_urls}
    counter = [0]
    cart = {"cart": catalogue_cart()}

    def worker():
        while not stop.is_set():
            limiter.wait()
            if stop.is_set():
                return
            with lock:
                idx = counter[0]
                counter[0] += 1
            url = base_urls[idx % len(base_urls)]
            t0 = time.perf_counter()
            try:
                status, _body = http_json("POST", f"{url}/quotes", cart, timeout=30)
                if status != 201:
                    with lock:
                        errors.append(f"{url} -> {status}")
            except Exception as exc:                       # connection errors count, never crash
                with lock:
                    errors.append(f"{url} -> {exc!r}")
            with lock:
                latencies.append((time.perf_counter() - t0) * 1000)
                per_replica[url] += 1

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(worker) for _ in range(concurrency)]
        time.sleep(duration)
        with lock:
            completed_in_window = len(latencies)
        window = time.perf_counter() - started
        stop.set()
        for f in futures:
            f.result()
    return {"latencies_ms": latencies, "errors": errors, "per_replica": per_replica,
            "elapsed_s": window, "completed": completed_in_window}


def profile_one_quote(rounds: int = 200) -> None:
    """cProfile the pricing of one catalogue quote in-process (no HTTP)."""
    import cProfile
    import io
    import pstats

    from app.engine.models import Cart
    from app.engine.quote import price_cart
    from app.engine.index import PreparedRules
    from app.engine.rules import parse_rules

    rules = parse_rules(catalogue_rules())
    prepared = PreparedRules(rules)          # the server prepares once per published version
    cart = Cart.model_validate(catalogue_cart())
    t0 = time.perf_counter()
    for _ in range(rounds):
        price_cart(cart, rules, prepared=prepared)
    plain_ms = (time.perf_counter() - t0) / rounds * 1000
    print(f"\nin-process price_cart (500 rules, 30 lines), unprofiled: {plain_ms:.2f} ms/quote")

    profiler = cProfile.Profile()
    profiler.enable()
    for _ in range(rounds):
        price_cart(cart, rules, prepared=prepared)
    profiler.disable()
    out = io.StringIO()
    pstats.Stats(profiler, stream=out).sort_stats("cumulative").print_stats(14)
    print(out.getvalue())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", action="append",
                    help="replica base URL (repeatable); default http://localhost:8000 and :8001")
    ap.add_argument("--rps", type=float, default=200.0)
    ap.add_argument("--duration", type=float, default=20.0)
    ap.add_argument("--concurrency", type=int, default=64)
    ap.add_argument("--no-publish", action="store_true", help="do not publish the 500-rule catalogue first")
    ap.add_argument("--profile", action="store_true", help="cProfile one in-process quote after the run")
    args = ap.parse_args(argv)
    base_urls = args.base_url or ["http://localhost:8000", "http://localhost:8001"]

    for url in base_urls:
        status, _ = http_json("GET", f"{url}/ready", timeout=5)
        if status != 200:
            print(f"LOAD FAILED: {url}/ready -> {status} (are the replicas running?)")
            return 1
    if not args.no_publish:
        version = publish_and_wait(base_urls, catalogue_rules(), "load-test catalogue (C6)")
        print(f"published 500-rule catalogue as version {version} on {len(base_urls)} replica(s)")

    print(f"driving POST /quotes at target {args.rps:g} RPS for {args.duration:g}s "
          f"(concurrency {args.concurrency}, {len(base_urls)} replica(s)) ...")
    res = run_load(base_urls, args.rps, args.duration, args.concurrency)
    lat = res["latencies_ms"]
    achieved = res["completed"] / res["elapsed_s"] if res["elapsed_s"] else 0.0
    p50, p95, p99 = percentile(lat, 50), percentile(lat, 95), percentile(lat, 99)
    print(f"completed {res['completed']} requests in {res['elapsed_s']:.1f}s "
          f"({res['per_replica']}) -> achieved {achieved:.1f} RPS (target {args.rps:g})")
    print(f"latency ms: p50 {p50:.1f}  p95 {p95:.1f}  p99 {p99:.1f}  max {max(lat) if lat else 0:.1f}")
    print(f"errors: {len(res['errors'])}" + (f" (first: {res['errors'][0]})" if res["errors"] else ""))

    ok = not res["errors"] and p95 < P95_TARGET_MS and achieved >= 0.95 * args.rps
    print("LOAD " + ("OK (p95 < 50 ms at target rate)" if ok else
                     "MISSED TARGET - see numbers above" + ("" if p95 < P95_TARGET_MS else "; run with --profile")))
    if args.profile or (not ok and p95 >= P95_TARGET_MS):
        profile_one_quote()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
