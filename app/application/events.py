"""The events this service publishes, and the commands it accepts.

Names are fully qualified and versioned, because they are a contract with services in
other repositories and other languages. ``arcadia.catalog.v1.OwnershipGranted`` is
matched by a string literal in the order service's saga; renaming it here breaks a
purchase flow with no compiler to warn anybody.
"""

from __future__ import annotations

# --- published on game-events --------------------------------------------

GAME_SUBMITTED = "arcadia.catalog.v1.GameSubmitted"
GAME_APPROVED = "arcadia.catalog.v1.GameApproved"
GAME_REJECTED = "arcadia.catalog.v1.GameRejected"
GAME_APPEALED = "arcadia.catalog.v1.GameAppealed"
GAME_PRICE_SUGGESTED = "arcadia.catalog.v1.GamePriceSuggested"
GAME_PRICE_SET = "arcadia.catalog.v1.GamePriceSet"
GAME_PUBLISHED = "arcadia.catalog.v1.GamePublished"
GAME_UPDATED = "arcadia.catalog.v1.GameUpdated"
GAME_VERSION_ADDED = "arcadia.catalog.v1.GameVersionAdded"

# The two replies the purchase saga waits for. The order service correlates them by
# order_id, so both payloads carry it.
OWNERSHIP_GRANTED = "arcadia.catalog.v1.OwnershipGranted"
OWNERSHIP_REVOKED = "arcadia.catalog.v1.OwnershipRevoked"
OWNERSHIP_GRANT_FAILED = "arcadia.catalog.v1.OwnershipGrantFailed"

# --- consumed from catalog-commands --------------------------------------

CMD_GRANT_OWNERSHIP = "arcadia.catalog.v1.GrantOwnershipCommand"
CMD_REVOKE_OWNERSHIP = "arcadia.catalog.v1.RevokeOwnershipCommand"

AGGREGATE_GAME = "game"
AGGREGATE_OWNERSHIP = "ownership"
