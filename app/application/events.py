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

# --- promotions and withdrawal, also on game-events -----------------------

GAME_WITHDRAWN = "arcadia.catalog.v1.GameWithdrawn"
GAME_RELISTED = "arcadia.catalog.v1.GameRelisted"
PROMOTION_PROPOSED = "arcadia.catalog.v1.PromotionProposed"
PROMOTION_APPROVED = "arcadia.catalog.v1.PromotionApproved"
PROMOTION_REJECTED = "arcadia.catalog.v1.PromotionRejected"
PROMOTION_CANCELLED = "arcadia.catalog.v1.PromotionCancelled"

# --- pre-orders -----------------------------------------------------------
#
# GAME_RELEASED is what the order service waits for: it captures the holds it placed. A
# separate event from GamePublished so a consumer can tell a launch from a pre-order release,
# and so capturing is triggered by exactly one thing.

PREORDERS_OPENED = "arcadia.catalog.v1.PreordersOpened"
GAME_RELEASED = "arcadia.catalog.v1.GameReleased"
