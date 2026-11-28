"""Ordered, append-only schema migrations (Level 2). Never edit an applied migration; add a new one."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATIONS: list[Migration] = [
    Migration(
        1,
        "rule_sets",
        """
        -- Immutable published rule-set versions.
        CREATE TABLE rule_sets (
            version     BIGINT PRIMARY KEY,
            rules       JSONB NOT NULL,
            checksum    TEXT NOT NULL,
            note        TEXT,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        -- Singleton pointer to the active version. Publishing = inserting a rule_sets row and
        -- moving this pointer in ONE transaction, so every replica sees old or new, never a mix.
        CREATE TABLE active_rule_set (
            id            SMALLINT PRIMARY KEY CHECK (id = 1),
            version       BIGINT NOT NULL REFERENCES rule_sets(version),
            activated_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        """,
    ),
    Migration(
        2,
        "quotes",
        """
        -- One row per persisted quote: the cart AS PRICED, the version used and the full result.
        -- Written once, never updated, so replay can always re-price the same inputs.
        CREATE TABLE quotes (
            id               UUID PRIMARY KEY,
            rule_set_version BIGINT NOT NULL REFERENCES rule_sets(version),
            cart             JSONB NOT NULL,
            max_evaluations  INT NOT NULL,
            result           JSONB NOT NULL,
            final_total      BIGINT NOT NULL,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX quotes_rule_set_version_idx ON quotes (rule_set_version);
        """,
    ),
    Migration(
        3,
        "offer_claims",
        """
        -- Cross-replica once-per-window redemption claims, keyed by (customer_id, rule_id).
        -- Row locking on this PK serialises concurrent claimers for the same customer+offer
        -- without a global lock; unrelated customers never contend.
        -- All time comparisons use PostgreSQL clock_timestamp() to avoid replica clock skew.
        CREATE TABLE offer_claims (
            customer_id TEXT NOT NULL,
            rule_id     TEXT NOT NULL,
            status      TEXT NOT NULL CHECK (status IN ('reserved', 'confirmed', 'released')),
            claimed_at  TIMESTAMPTZ NOT NULL,
            expires_at  TIMESTAMPTZ,
            quote_id    UUID NOT NULL REFERENCES quotes(id),
            PRIMARY KEY (customer_id, rule_id)
        );
        CREATE INDEX offer_claims_quote_idx ON offer_claims (quote_id);
        """,
    ),
    Migration(
        4,
        "quotes_created_at_brin",
        """
        -- Level 3 simulation reads stored quotes by time window. quotes is append-only and
        -- created_at grows with insertion order, so a BRIN index (a few KB, one tiny update per
        -- block range) serves window scans while adding almost nothing to each quote INSERT.
        CREATE INDEX quotes_created_at_brin ON quotes USING BRIN (created_at);
        """,
    ),
]
