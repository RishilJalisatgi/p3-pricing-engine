"""Shared helpers for harness scripts (kept out of app code on purpose)."""
import json
import pathlib
import urllib.error
import urllib.request

GOLDEN_DIR = pathlib.Path(__file__).resolve().parent.parent / "tests" / "golden"

PRICED_AT = "2026-11-28T10:00:00Z"


def load_golden() -> list[dict]:
    return [c for f in sorted(GOLDEN_DIR.glob("golden_*.json")) for c in json.loads(f.read_text())]


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile (values need not be sorted)."""
    if not values:
        return 0.0
    import math
    ordered = sorted(values)
    rank = max(1, math.ceil(len(ordered) * pct / 100))
    return ordered[min(rank, len(ordered)) - 1]


# ---------------------------------------------------------------- Level 2 scenarios (500 rules / 30 lines)
def catalogue_rules(variant: int = 0) -> list[dict]:
    """500 rules over 500 SKUs (one rule per SKU, alternating percent/fixed).

    `variant` changes every percent by a fixed offset, so two variants price the
    same cart to different totals - used to prove quotes never mix versions.
    """
    rules = []
    for j in range(500):
        if j % 2:
            rules.append({"id": f"R{j}", "type": "percentage_discount",
                          "target": {"sku": f"s{j}"}, "percent": 10 + (j % 4) * 5 + variant})
        else:
            rules.append({"id": f"R{j}", "type": "fixed_discount",
                          "target": {"sku": f"s{j}"}, "amount": 100 + (j % 7) * 50 + variant * 10})
    return rules


def catalogue_cart() -> dict:
    """30 lines, SKUs s0..s29, one unit each."""
    return {"priced_at": PRICED_AT,
            "lines": [{"sku": f"s{i}", "unit_price": 1000 + (i * 37) % 2000, "qty": 1,
                       "category": f"c{i % 6}"} for i in range(30)]}


ONCE_RULES = [{"id": "O1", "type": "once_per_30_days", "percent": 20, "target": {"sku": "s0"}}]


def once_cart(customer_id: str) -> dict:
    return {"priced_at": PRICED_AT,
            "customer": {"customer_id": customer_id},
            "lines": [{"sku": "s0", "unit_price": 2000, "qty": 1}]}


# ---------------------------------------------------------------- tiny stdlib HTTP client
# Default: a fresh TCP connection per request (the historical behaviour). Setting
# HARNESS_KEEP_ALIVE=1 reuses per-thread HTTP/1.1 keep-alive connections instead,
# like standard load tools (k6/wrk/Locust). Which is faster depends on the host's
# TCP path: on the owner's Docker Desktop/Windows setup keep-alive measured WORSE
# (p50 59 vs ~26 ms - that port proxy handles persistent connections poorly), while
# on native Linux networking the two are indistinguishable. The toggle exists so
# the two modes can be A/B-tested back-to-back; server work per request (pricing,
# one INSERT, full response) is identical either way.
import http.client
import os
import threading
import urllib.parse

KEEP_ALIVE = os.environ.get("HARNESS_KEEP_ALIVE", "0").strip().lower() in ("1", "true", "yes")
_local = threading.local()


def _connection(parts, timeout: float) -> http.client.HTTPConnection:
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    key = (parts.hostname, parts.port or 80)
    conn = conns.get(key)
    if conn is None:
        conn = conns[key] = http.client.HTTPConnection(parts.hostname, parts.port or 80,
                                                       timeout=timeout)
    elif conn.sock is not None:
        conn.sock.settimeout(timeout)
    return conn


def _drop(parts) -> None:
    conns = getattr(_local, "conns", {})
    conn = conns.pop((parts.hostname, parts.port or 80), None)
    if conn is not None:
        conn.close()


def http_json(method: str, url: str, body: dict | None = None, timeout: float = 30.0):
    """Returns (status, parsed_json). HTTP errors are returned, not raised."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"content-type": "application/json"}
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http":                       # not used by the harnesses; keep urllib for it
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return exc.code, {"raw": raw.decode(errors="replace")}
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    if not KEEP_ALIVE:
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return _parsed(resp.status, raw)
        finally:
            conn.close()
    for attempt in (1, 2):
        conn = _connection(parts, timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            break
        except (http.client.HTTPException, OSError):
            _drop(parts)                             # stale/idled-out connection: reopen once
            if attempt == 2:
                raise
    return _parsed(resp.status, raw)


def _parsed(status: int, raw: bytes):
    try:
        return status, json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return status, {"raw": raw.decode(errors="replace")}


def wait_active(base_url: str, version: int, timeout: float = 15.0, consecutive: int = 25) -> bool:
    """Poll GET /rule-sets/active until this replica prices with `version`.

    A replica may run several worker processes behind one port and each adopts a new version on
    its own poll, so one 200 only proves ONE worker has it. Each call opens a fresh connection,
    so requiring `consecutive` straight hits makes it overwhelmingly likely every worker has it.
    """
    import time
    deadline = time.time() + timeout
    streak = 0
    while time.time() < deadline:
        status, body = http_json("GET", f"{base_url}/rule-sets/active", timeout=5)
        if status == 200 and body.get("version") == version:
            streak += 1
            if streak >= consecutive:
                return True
            continue
        streak = 0
        time.sleep(0.1)
    return False


def publish_and_wait(base_urls: list[str], rules: list[dict], note: str) -> int:
    """Publish on the first replica; wait until every replica prices with it. Returns the version."""
    status, body = http_json("POST", f"{base_urls[0]}/rule-sets", {"rules": rules, "note": note})
    if status != 201:
        raise RuntimeError(f"publish failed: {status} {body}")
    version = body["version"]
    for url in base_urls:
        if not wait_active(url, version):
            raise RuntimeError(f"replica {url} did not adopt version {version}")
    return version
