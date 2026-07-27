"""Ownership: who is entitled to play what.

Ownership lives in Catalog, not in the order service. §7.4 of the architecture
document is explicit about it, and the reason is sound: an order is a financial record
of something that happened once, while ownership is a current fact that a refund or a
chargeback can take away. Keeping the entitlement next to the game means "may this
user download this build" is answered without asking another service.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.platform import errors


class OwnershipStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


REASON_ALREADY_OWNED = "GAME_ALREADY_OWNED"
REASON_NOT_OWNED = "GAME_NOT_OWNED"


@dataclass(slots=True)
class Ownership:
    """One user's entitlement to one game."""

    id: str
    game_id: str
    owner_id: str
    order_id: str
    status: OwnershipStatus = OwnershipStatus.ACTIVE
    granted_at: datetime | None = None
    revoked_at: datetime | None = None
    # gifted_by is set when the entitlement came from someone else's purchase, which
    # is what lets the recipient be shown who sent it.
    gifted_by: str = ""

    @classmethod
    def grant(
        cls,
        *,
        ownership_id: str,
        game_id: str,
        owner_id: str,
        order_id: str,
        gifted_by: str = "",
        now: datetime,
    ) -> Ownership:
        return cls(
            id=ownership_id,
            game_id=game_id,
            owner_id=owner_id,
            order_id=order_id,
            gifted_by=gifted_by,
            granted_at=now,
        )

    @property
    def is_active(self) -> bool:
        return self.status is OwnershipStatus.ACTIVE

    def revoke(self, *, now: datetime) -> bool:
        """Withdraw the entitlement. Returns whether anything changed.

        Revoking an already-revoked entitlement is not an error. The saga's
        compensation path can run twice — Kafka delivers at least once — and the
        second run must be a no-op rather than a failure that dead-letters a
        compensation.
        """
        if self.status is OwnershipStatus.REVOKED:
            return False
        self.status = OwnershipStatus.REVOKED
        self.revoked_at = now
        return True

    def restore(self, *, order_id: str, now: datetime) -> None:
        """Re-grant a revoked entitlement.

        Happens when a user buys a game they previously refunded. Reusing the row
        keeps one history per (user, game) instead of accumulating rows nobody
        queries.
        """
        if self.status is OwnershipStatus.ACTIVE:
            raise errors.conflict(
                f"user {self.owner_id} already owns game {self.game_id}",
                reason=REASON_ALREADY_OWNED,
            )
        self.status = OwnershipStatus.ACTIVE
        self.order_id = order_id
        self.granted_at = now
        self.revoked_at = None
