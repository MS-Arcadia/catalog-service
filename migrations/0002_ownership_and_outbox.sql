-- Entitlements, and the outbox that announces them.

CREATE TABLE IF NOT EXISTS ownerships (
    id         TEXT        PRIMARY KEY,
    game_id    TEXT        NOT NULL,
    owner_id   TEXT        NOT NULL,
    order_id   TEXT        NOT NULL,
    status     TEXT        NOT NULL,
    -- Set when the entitlement came from someone else's purchase, so the recipient can
    -- be shown who sent it.
    gifted_by  TEXT        NOT NULL DEFAULT '',
    granted_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,

    CONSTRAINT ownership_status_known CHECK (status IN ('ACTIVE','REVOKED')),

    -- One entitlement per user per game. Enforced by the database, not by the
    -- application remembering to look, which is what makes a concurrent double-grant
    -- impossible rather than merely unlikely.
    CONSTRAINT uq_ownership_game_owner UNIQUE (game_id, owner_id),

    -- The purchase saga's idempotency key. A redelivered GrantOwnershipCommand collides
    -- here instead of creating a second entitlement.
    CONSTRAINT uq_ownership_order UNIQUE (order_id),

    CONSTRAINT ownership_revoked_has_timestamp CHECK (
        (status = 'REVOKED') = (revoked_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS ix_ownerships_game_id      ON ownerships (game_id);
CREATE INDEX IF NOT EXISTS ix_ownerships_owner_id     ON ownerships (owner_id);
CREATE INDEX IF NOT EXISTS ix_ownerships_owner_status ON ownerships (owner_id, status);

-- The transactional outbox.
--
-- A row is written in the same transaction as the state change it describes, so either
-- both land or neither does. The dispatcher drains it afterwards. That makes delivery
-- at-least-once, which is why every consumer on the platform deduplicates on event_id.
CREATE TABLE IF NOT EXISTS outbox_messages (
    id            BIGSERIAL   PRIMARY KEY,
    event_id      TEXT        NOT NULL UNIQUE,
    event_type    TEXT        NOT NULL,
    topic         TEXT        NOT NULL,
    partition_key TEXT        NOT NULL,
    envelope      JSONB       NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at  TIMESTAMPTZ,
    attempts      INTEGER     NOT NULL DEFAULT 0,
    last_error    TEXT
);

-- The dispatcher's only query: unpublished, not yet exhausted, oldest first. Partial,
-- so it stays small however much history the table accumulates.
CREATE INDEX IF NOT EXISTS ix_outbox_pending
    ON outbox_messages (id)
    WHERE published_at IS NULL;
