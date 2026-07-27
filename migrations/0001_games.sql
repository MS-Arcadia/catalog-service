-- Games, builds, artwork and the review trail.
--
-- Money is two columns — an integer minor amount and a currency code — never NUMERIC.
-- A price is a count of the currency's minor unit; storing it as a decimal invites
-- somebody to average it, and floats to lose it.

CREATE TABLE IF NOT EXISTS games (
    id                       TEXT        PRIMARY KEY,
    developer_id             TEXT        NOT NULL,
    title                    TEXT        NOT NULL,
    description              TEXT        NOT NULL DEFAULT '',
    min_requirements         TEXT        NOT NULL DEFAULT '',
    state                    TEXT        NOT NULL,
    genres                   TEXT[]      NOT NULL DEFAULT '{}',
    tags                     TEXT[]      NOT NULL DEFAULT '{}',

    suggested_price_minor    BIGINT,
    suggested_price_currency TEXT,
    final_price_minor        BIGINT,
    final_price_currency     TEXT,

    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at             TIMESTAMPTZ,

    -- Optimistic concurrency. Two writers who both read version 3 cannot both write
    -- version 4.
    version                  INTEGER     NOT NULL DEFAULT 0,

    CONSTRAINT games_state_known CHECK (
        state IN ('DRAFT','SUBMITTED','IN_REVIEW','APPROVED','REJECTED','APPEALED','PRICED','PUBLISHED')
    ),
    -- A negative price would mean paying somebody to take the game. Zero is allowed:
    -- a festival, or a developer, may make a game free.
    CONSTRAINT games_price_non_negative CHECK (
        (final_price_minor IS NULL OR final_price_minor >= 0)
        AND (suggested_price_minor IS NULL OR suggested_price_minor >= 0)
    ),
    -- An amount without a currency is not an amount.
    CONSTRAINT games_price_has_currency CHECK (
        (final_price_minor IS NULL) = (final_price_currency IS NULL)
        AND (suggested_price_minor IS NULL) = (suggested_price_currency IS NULL)
    ),
    -- The invariant Game.publish() enforces, restated where nothing can bypass it.
    CONSTRAINT games_published_has_price CHECK (
        state <> 'PUBLISHED' OR final_price_minor IS NOT NULL
    )
);

CREATE INDEX IF NOT EXISTS ix_games_developer_id       ON games (developer_id);
CREATE INDEX IF NOT EXISTS ix_games_state              ON games (state);
CREATE INDEX IF NOT EXISTS ix_games_state_published_at ON games (state, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_games_developer_state    ON games (developer_id, state);
-- The storefront's default browse: published games, newest first.
CREATE INDEX IF NOT EXISTS ix_games_genres_gin         ON games USING GIN (genres);

CREATE TABLE IF NOT EXISTS game_versions (
    id          TEXT        PRIMARY KEY,
    game_id     TEXT        NOT NULL REFERENCES games (id) ON DELETE CASCADE,
    version     TEXT        NOT NULL,
    -- An id in the media service. Catalog stores references, never bytes: a 4 GB build
    -- has no business in this database.
    file_ref    TEXT        NOT NULL,
    size_bytes  BIGINT      NOT NULL DEFAULT 0,
    notes       TEXT        NOT NULL DEFAULT '',
    uploaded_at TIMESTAMPTZ NOT NULL,

    CONSTRAINT uq_game_version UNIQUE (game_id, version),
    CONSTRAINT game_versions_size_non_negative CHECK (size_bytes >= 0)
);

CREATE INDEX IF NOT EXISTS ix_game_versions_game_id ON game_versions (game_id);

CREATE TABLE IF NOT EXISTS game_media (
    id        TEXT    PRIMARY KEY,
    game_id   TEXT    NOT NULL REFERENCES games (id) ON DELETE CASCADE,
    kind      TEXT    NOT NULL,
    media_ref TEXT    NOT NULL,
    position  INTEGER NOT NULL DEFAULT 0,

    CONSTRAINT game_media_kind_known CHECK (kind IN ('TEASER','IMAGE'))
);

CREATE INDEX IF NOT EXISTS ix_game_media_game_id ON game_media (game_id);
-- At most one teaser per game, enforced here rather than only in the aggregate.
CREATE UNIQUE INDEX IF NOT EXISTS uq_game_media_one_teaser
    ON game_media (game_id) WHERE kind = 'TEASER';

CREATE TABLE IF NOT EXISTS review_workflow (
    id          TEXT        PRIMARY KEY,
    game_id     TEXT        NOT NULL REFERENCES games (id) ON DELETE CASCADE,
    support_id  TEXT        NOT NULL,
    decision    TEXT        NOT NULL,
    note        TEXT        NOT NULL DEFAULT '',
    appealed    BOOLEAN     NOT NULL DEFAULT FALSE,
    appeal_note TEXT        NOT NULL DEFAULT '',
    at          TIMESTAMPTZ NOT NULL,

    CONSTRAINT review_decision_known CHECK (decision IN ('APPROVED','REJECTED')),
    -- The requirement that a rejection must explain itself. In the database as well as
    -- the domain, because a developer with only "rejected" has nothing to fix.
    CONSTRAINT review_rejection_has_note CHECK (
        decision <> 'REJECTED' OR length(btrim(note)) > 0
    )
);

CREATE INDEX IF NOT EXISTS ix_review_workflow_game_id ON review_workflow (game_id, at DESC);
