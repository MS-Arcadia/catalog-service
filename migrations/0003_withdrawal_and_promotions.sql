-- Taking a game off sale, and festival discounts.
--
-- Requirement 1.9 asks for a discount applied by Support *with the developer's approval*, so a
-- promotion is a row with a state rather than a price column somebody can overwrite. And
-- withdrawal is added because the architecture document's state machine has no way to stop
-- selling a game at all — Support needs one for reported content, a developer to retire a
-- title.

-- WITHDRAWN joins the state machine. Existing owners keep their entitlement; this affects what
-- can be bought, not what can be played.
ALTER TABLE games DROP CONSTRAINT IF EXISTS games_state_known;
ALTER TABLE games ADD CONSTRAINT games_state_known CHECK (
    state IN ('DRAFT','SUBMITTED','IN_REVIEW','APPROVED','REJECTED','APPEALED','PRICED',
              'PUBLISHED','WITHDRAWN')
);

ALTER TABLE games ADD COLUMN IF NOT EXISTS withdrawn_at       TIMESTAMPTZ;
ALTER TABLE games ADD COLUMN IF NOT EXISTS withdrawal_reason  TEXT NOT NULL DEFAULT '';

-- A withdrawn game was published, so it has a price. Restated for the same reason the
-- published-has-price constraint exists: the invariant should survive a manual UPDATE.
ALTER TABLE games DROP CONSTRAINT IF EXISTS games_published_has_price;
ALTER TABLE games ADD CONSTRAINT games_published_has_price CHECK (
    state NOT IN ('PUBLISHED','WITHDRAWN') OR final_price_minor IS NOT NULL
);

ALTER TABLE games DROP CONSTRAINT IF EXISTS games_withdrawn_has_timestamp;
ALTER TABLE games ADD CONSTRAINT games_withdrawn_has_timestamp CHECK (
    (state = 'WITHDRAWN') = (withdrawn_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS promotions (
    id            TEXT        PRIMARY KEY,
    game_id       TEXT        NOT NULL REFERENCES games (id) ON DELETE CASCADE,

    -- Basis points off, never a percentage or a decimal: 2000 is 20%, 10000 makes the game
    -- free. The same reason money is an integer — there is no rounding argument about what
    -- "12.5% off" means.
    discount_bps  INTEGER     NOT NULL,

    state         TEXT        NOT NULL,
    starts_at     TIMESTAMPTZ NOT NULL,
    ends_at       TIMESTAMPTZ NOT NULL,

    proposed_by   TEXT        NOT NULL,
    -- The Festival service's id, if this belongs to one. No foreign key: that row lives in
    -- another service's database.
    festival_id   TEXT        NOT NULL DEFAULT '',
    note          TEXT        NOT NULL DEFAULT '',

    decided_by    TEXT        NOT NULL DEFAULT '',
    decision_note TEXT        NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at    TIMESTAMPTZ,

    CONSTRAINT promotion_state_known CHECK (
        state IN ('PENDING','ACTIVE','REJECTED','CANCELLED')
    ),

    -- 100% is allowed: requirement 1.9 permits a game being made free. Above it would mean
    -- paying people to take the game.
    CONSTRAINT promotion_discount_in_range CHECK (discount_bps > 0 AND discount_bps <= 10000),

    CONSTRAINT promotion_window_ordered CHECK (ends_at > starts_at),

    -- A decided promotion records who decided it. Without this an ACTIVE promotion could
    -- exist with nobody accountable for having approved it, which is the whole point of the
    -- approval step.
    CONSTRAINT promotion_decided_has_decider CHECK (
        state = 'PENDING' OR length(decided_by) > 0
    )
);

CREATE INDEX IF NOT EXISTS ix_promotions_game_id ON promotions (game_id);

-- Only one promotion may await the developer's decision at a time. Two pending proposals
-- would mean approving one without knowing the other exists.
CREATE UNIQUE INDEX IF NOT EXISTS uq_promotion_one_pending_per_game
    ON promotions (game_id) WHERE state = 'PENDING';

-- The lookup that decides a price: this game's promotions that could be live now.
CREATE INDEX IF NOT EXISTS ix_promotions_live
    ON promotions (game_id, starts_at, ends_at) WHERE state = 'ACTIVE';

CREATE INDEX IF NOT EXISTS ix_promotions_festival
    ON promotions (festival_id) WHERE festival_id <> '';
