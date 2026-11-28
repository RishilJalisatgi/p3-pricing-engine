"""Versioned rule sets (Level 2 / C2).

* `RuleSetStore`  - PostgreSQL: atomic publish, read by version, read of the active pointer.
* `CompiledRuleSet` - immutable, already-parsed rules of ONE version.
* `RuleSetCache`  - per-replica cache. `current()` NEVER touches the database, so pricing never
  waits on it; a daemon thread (and every local publish) only moves the active pointer forward.

Consistency model: versions are immutable rows. Publish inserts a version and moves the
singleton `active_rule_set` pointer in ONE transaction, serialised by an advisory lock, so a
reader sees the old or the new version, never a mix, and the pointer only ever increases.
A replica may keep pricing with the previous version for up to ACTIVE_POLL_MS after a publish
on another replica; every quote records the version it actually used.
"""
import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass
from typing import Optional, Sequence

from psycopg.types.json import Jsonb

from app.db import Database
from app.engine.rules import parse_rules

log = logging.getLogger("p3.rulesets")

# Serialises publishes (distinct from the migration lock): version allocation + pointer move.
PUBLISH_LOCK_KEY = 7_203_002


class RuleSetIntegrityError(RuntimeError):
    """Stored rules do not match their stored checksum."""


def dump_rules(rules: Sequence) -> list[dict]:
    return [r.model_dump(mode="json", exclude_none=True) for r in rules]


def checksum_of(dumped: list[dict]) -> str:
    canonical = json.dumps(dumped, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StoredRuleSet:
    version: int
    rules: list[dict]          # JSON as stored
    checksum: str
    note: Optional[str]
    created_at: object
    activated_at: object = None


class RuleCatalog:
    """Rules indexed by the sku/category they reference (Level 2 / C5).

    Built once when a version is compiled, so a replica can find the rules
    that could possibly touch a cart without scanning the whole rule set.
    Rules that reference no sku/category (order thresholds, gated order-level
    rewards) are always relevant.
    """

    def __init__(self, rules: Sequence):
        self.by_sku: dict[str, list[str]] = {}
        self.by_category: dict[str, list[str]] = {}
        self.always: list[str] = []
        for r in rules:
            keys = _referenced_keys(r)
            if not keys:
                self.always.append(r.id)
            for kind, name in keys:
                index = self.by_sku if kind == "sku" else self.by_category
                index.setdefault(name, []).append(r.id)

    def __eq__(self, other):
        return (isinstance(other, RuleCatalog) and self.by_sku == other.by_sku
                and self.by_category == other.by_category and self.always == other.always)

    def relevant_ids(self, cart) -> set:
        ids = set(self.always)
        for ln in cart.lines:
            ids.update(self.by_sku.get(ln.sku, ()))
            if ln.category is not None:
                ids.update(self.by_category.get(ln.category, ()))
        return ids

    def relevant(self, rules: Sequence, cart) -> tuple:
        ids = self.relevant_ids(cart)
        return tuple(r for r in rules if r.id in ids)


def _referenced_keys(rule) -> set:
    matches = []
    if getattr(rule, "target", None) is not None:
        matches.append(rule.target)
    for attr in ("buy", "get"):
        if getattr(rule, attr, None) is not None:
            matches.append(getattr(rule, attr))
    matches.extend(getattr(rule, "items", []) or [])
    return {("sku", m.sku) if m.sku is not None else ("category", m.category) for m in matches}


@dataclass(frozen=True)
class CompiledRuleSet:
    """Immutable: the rules of one version, parsed once."""
    version: int
    checksum: str
    rules: tuple
    by_id: dict
    note: Optional[str]
    created_at: object
    raw: tuple                 # JSON form, for the read endpoints
    catalog: RuleCatalog       # sku/category index over `rules` (C5)
    prepared: object = None    # engine PreparedRules for `rules`, built once (perf pass)
    has_once_rules: bool = False

    @classmethod
    def from_stored(cls, s: StoredRuleSet) -> "CompiledRuleSet":
        if checksum_of(s.rules) != s.checksum:
            raise RuleSetIntegrityError(f"rule set v{s.version} does not match its checksum")
        rules = tuple(parse_rules(s.rules))
        from app.engine.index import PreparedRules
        from app.engine.rules import OncePer30Days
        return cls(s.version, s.checksum, rules, {r.id: r for r in rules}, s.note, s.created_at,
                   tuple(s.rules), RuleCatalog(rules), PreparedRules(rules),
                   any(isinstance(r, OncePer30Days) for r in rules))

    def relevant_rules(self, cart) -> tuple:
        """The rules that could possibly touch this cart (catalog filter, order preserved).

        Pricing still runs full eligibility on every rule for the trace; this is
        the upfront relevance filter the optimizer's index starts from.
        """
        return self.catalog.relevant(self.rules, cart)


_COLS = "rs.version, rs.rules, rs.checksum, rs.note, rs.created_at"


def _stored(row, activated=False) -> StoredRuleSet:
    return StoredRuleSet(row["version"], row["rules"], row["checksum"], row["note"], row["created_at"],
                         row["activated_at"] if activated else None)


class RuleSetStore:
    def __init__(self, db: Database):
        self.db = db

    # ---- write -------------------------------------------------------------------------
    def publish(self, rules: Sequence, note: Optional[str] = None) -> StoredRuleSet:
        """Validated rules in -> new immutable version, made active. All-or-nothing."""
        dumped = dump_rules(rules)
        with self.db.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLISH_LOCK_KEY,))
            row = self._insert_version(conn, dumped, note)
            self._move_pointer(conn, row["version"])
        return _stored(row)

    @staticmethod
    def _insert_version(conn, dumped: list[dict], note: Optional[str]):
        return conn.execute(
            "INSERT INTO rule_sets (version, rules, checksum, note) "
            "VALUES ((SELECT COALESCE(MAX(version), 0) + 1 FROM rule_sets), %s, %s, %s) "
            "RETURNING version, rules, checksum, note, created_at",
            (Jsonb(dumped), checksum_of(dumped), note),
        ).fetchone()

    @staticmethod
    def _move_pointer(conn, version: int) -> None:
        conn.execute(
            "INSERT INTO active_rule_set (id, version) VALUES (1, %s) "
            "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, activated_at = clock_timestamp()",
            (version,),
        )

    # ---- read --------------------------------------------------------------------------
    def get(self, version: int) -> Optional[StoredRuleSet]:
        with self.db.connection() as conn:
            row = conn.execute(f"SELECT {_COLS}, NULL AS activated_at FROM rule_sets rs WHERE version = %s",
                               (version,)).fetchone()
        return _stored(row) if row else None

    def get_active_version(self) -> Optional[int]:
        """The tiny pointer read used by the background refresh."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT version FROM active_rule_set WHERE id = 1").fetchone()
        return row["version"] if row else None

    def get_active(self) -> Optional[StoredRuleSet]:
        """(version, rules) of the active set from ONE statement = one consistent snapshot."""
        with self.db.connection() as conn:
            row = conn.execute(
                f"SELECT {_COLS}, a.activated_at FROM active_rule_set a JOIN rule_sets rs USING (version) "
                "WHERE a.id = 1").fetchone()
        return _stored(row, activated=True) if row else None


class RuleSetCache:
    """Per-replica cache of compiled rule sets.

    current()      - active compiled set (or None if nothing was ever published); no DB access.
    get(version)   - cached set, else loaded once from the DB (used by replay, never by pricing).
    refresh()      - adopt the DB's active pointer (forward only). Called by the poll thread.
    publish()      - publish via the store and adopt the new version immediately on this replica.
    """

    def __init__(self, store: RuleSetStore, poll_ms: Optional[int] = None):
        self.store = store
        self.poll_ms = int(os.environ.get("ACTIVE_POLL_MS", "200")) if poll_ms is None else poll_ms
        self._compiled: dict[int, CompiledRuleSet] = {}      # immutable entries, never invalidated
        self._active: Optional[CompiledRuleSet] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def current(self) -> Optional[CompiledRuleSet]:
        return self._active                                    # single attribute read, no I/O

    def get(self, version: int) -> Optional[CompiledRuleSet]:
        hit = self._compiled.get(version)
        if hit is not None:
            return hit
        stored = self.store.get(version)
        return self._remember(CompiledRuleSet.from_stored(stored)) if stored else None

    def refresh(self) -> Optional[CompiledRuleSet]:
        version = self.store.get_active_version()
        if version is None:
            return self._active
        compiled = self._compiled.get(version)
        if compiled is None:
            compiled = self.get(version)
        if compiled is not None:
            self._advance(compiled)
        return self._active

    def publish(self, rules: Sequence, note: Optional[str] = None) -> CompiledRuleSet:
        stored = self.store.publish(rules, note)
        compiled = self._remember(CompiledRuleSet.from_stored(stored))
        self._advance(compiled)
        return compiled

    # ---- internals ---------------------------------------------------------------------
    def _remember(self, compiled: CompiledRuleSet) -> CompiledRuleSet:
        with self._lock:
            return self._compiled.setdefault(compiled.version, compiled)

    def _advance(self, compiled: CompiledRuleSet) -> None:
        """Pointer is monotonic in the DB, so the cache only moves forward (a slow poll that read an
        older pointer can never undo a newer local publish)."""
        with self._lock:
            if self._active is None or compiled.version > self._active.version:
                self._active = compiled

    # ---- background refresh ------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None or self.poll_ms <= 0:
            return
        self._thread = threading.Thread(target=self._run, name="ruleset-refresh", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self.poll_ms / 1000):
            try:
                self.refresh()
            except Exception:                                  # DB blip: keep serving the cached version
                log.warning("active rule-set refresh failed; keeping current version", exc_info=True)
