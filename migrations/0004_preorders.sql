-- Pre-orders. Requirement 1.5.
--
-- A state of its own because "on sale" and "playable" stop being the same thing: money is
-- committed now against a release date, and the entitlement is granted when the game ships.

ALTER TABLE games DROP CONSTRAINT IF EXISTS games_state_known;
ALTER TABLE games ADD CONSTRAINT games_state_known CHECK (
    state IN ('DRAFT','SUBMITTED','IN_REVIEW','APPROVED','REJECTED','APPEALED','PRICED',
              'PREORDER','PUBLISHED','WITHDRAWN')
);

-- When a pre-ordered game becomes playable, and the date shown to a buyer committing money
-- before there is anything to download.
ALTER TABLE games ADD COLUMN IF NOT EXISTS release_at TIMESTAMPTZ;

-- A pre-order commits a specific amount of somebody's money, so the price must already be
-- fixed. Holding funds against a price that could still change would be indefensible.
ALTER TABLE games DROP CONSTRAINT IF EXISTS games_published_has_price;
ALTER TABLE games ADD CONSTRAINT games_published_has_price CHECK (
    state NOT IN ('PUBLISHED','WITHDRAWN','PREORDER') OR final_price_minor IS NOT NULL
);

ALTER TABLE games DROP CONSTRAINT IF EXISTS games_preorder_has_release_date;
ALTER TABLE games ADD CONSTRAINT games_preorder_has_release_date CHECK (
    state <> 'PREORDER' OR release_at IS NOT NULL
);

-- Finding what is coming soon, which is the storefront's other list beside "new releases".
CREATE INDEX IF NOT EXISTS ix_games_preorder_release
    ON games (release_at) WHERE state = 'PREORDER';
