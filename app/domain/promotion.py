"""Promotions: a festival discount, or a game made free for a while.

Requirement 1.9 asks for two things that look like one: *Support applies* a discount, *with
the developer's approval*. Both halves matter, so a promotion has a state of its own rather
than being a price column somebody with the right role can overwrite.

The other thing this file is careful about is time. A discount has a window, and "is it
discounted" is only answerable relative to a moment — which is why nothing here reads a
clock. The caller passes `now`, exactly as the rest of the domain does, so a price is
reproducible and testable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.platform import errors
from app.platform.money import Money

# The most a promotion may take off. 100% is allowed — requirement 1.9 explicitly permits a
# game being made free — but a value above it would mean paying people to take the game.
MAX_DISCOUNT_BPS = 10_000

REASON_ALREADY_PENDING = "PROMOTION_ALREADY_PENDING"
REASON_NOT_PENDING = "PROMOTION_NOT_PENDING"
REASON_NO_PROMOTION = "NO_PROMOTION"
REASON_BAD_WINDOW = "PROMOTION_WINDOW_INVALID"
REASON_BAD_DISCOUNT = "PROMOTION_DISCOUNT_INVALID"


class PromotionState(StrEnum):
    """Requirement 1.9's approval step, made explicit.

    A promotion Support has proposed is not a promotion yet. Only ``ACTIVE`` affects a price,
    which is what stops a discount reaching a storefront without the developer having agreed
    to it.
    """

    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


@dataclass(slots=True)
class Promotion:
    """A proposed or agreed reduction in a game's price."""

    id: str
    game_id: str
    # Basis points off the game's price. 2000 is 20%; 10000 makes it free.
    discount_bps: int
    state: PromotionState
    starts_at: datetime
    ends_at: datetime
    proposed_by: str
    # The festival this belongs to, if any. Opaque here: the Festival service owns festivals,
    # and this is only a reference so its promotions can be found again.
    festival_id: str = ""
    note: str = ""
    decided_by: str = ""
    decision_note: str = ""
    created_at: datetime | None = None
    decided_at: datetime | None = None

    @classmethod
    def propose(
        cls,
        *,
        promotion_id: str,
        game_id: str,
        discount_bps: int,
        starts_at: datetime,
        ends_at: datetime,
        proposed_by: str,
        festival_id: str = "",
        note: str = "",
        now: datetime,
    ) -> Promotion:
        """Support proposes. Nothing changes for a buyer until the developer approves."""
        if discount_bps <= 0 or discount_bps > MAX_DISCOUNT_BPS:
            raise errors.invalid_argument(
                f"a discount must be between 1 and {MAX_DISCOUNT_BPS} basis points "
                f"(1 = 0.01%, {MAX_DISCOUNT_BPS} = free); got {discount_bps}",
                reason=REASON_BAD_DISCOUNT,
            )
        if ends_at <= starts_at:
            raise errors.invalid_argument(
                "a promotion must end after it starts", reason=REASON_BAD_WINDOW
            )
        if ends_at <= now:
            # A window entirely in the past can never take effect, so accepting it would
            # create something that looks like a promotion and does nothing.
            raise errors.invalid_argument(
                "a promotion cannot end in the past", reason=REASON_BAD_WINDOW
            )

        return cls(
            id=promotion_id,
            game_id=game_id,
            discount_bps=discount_bps,
            state=PromotionState.PENDING,
            starts_at=starts_at,
            ends_at=ends_at,
            proposed_by=proposed_by,
            festival_id=festival_id.strip()[:64],
            note=note.strip()[:2000],
            created_at=now,
        )

    # --- the developer's decision ----------------------------------------

    def approve(self, *, developer_id: str, now: datetime) -> None:
        self._require_pending("approve")
        self.state = PromotionState.ACTIVE
        self.decided_by = developer_id
        self.decided_at = now

    def reject(self, *, developer_id: str, note: str = "", now: datetime) -> None:
        self._require_pending("reject")
        self.state = PromotionState.REJECTED
        self.decided_by = developer_id
        self.decision_note = note.strip()[:2000]
        self.decided_at = now

    def cancel(self, *, cancelled_by: str, now: datetime) -> bool:
        """End a promotion early. Returns whether anything changed.

        Allowed from PENDING or ACTIVE, by either Support or the developer: a promotion that
        turns out to be wrong should be stoppable by whoever notices, and cancelling one that
        has already ended is a no-op rather than an error.
        """
        if self.state not in (PromotionState.PENDING, PromotionState.ACTIVE):
            return False
        self.state = PromotionState.CANCELLED
        self.decided_by = cancelled_by
        self.decided_at = now
        return True

    def _require_pending(self, action: str) -> None:
        if self.state is not PromotionState.PENDING:
            raise errors.conflict(
                f"cannot {action} a promotion that is {self.state}",
                reason=REASON_NOT_PENDING,
                state=str(self.state),
            )

    # --- effect on a price -----------------------------------------------

    def is_live_at(self, now: datetime) -> bool:
        """Whether this promotion is affecting the price right now.

        Both halves are required: approved by the developer, and inside its window. A promotion
        that has expired is left ACTIVE rather than being swept to a terminal state — there is
        no job to run, and "was active, window has passed" is the honest record of what
        happened.
        """
        return self.state is PromotionState.ACTIVE and self.starts_at <= now < self.ends_at

    def apply_to(self, price: Money) -> Money:
        """The discounted price.

        Rounds the *discount* rather than the result, so the buyer is never charged a unit more
        than the percentage implies. Floored at zero: a 100% discount makes the game free, not
        negative.
        """
        reduction = price.basis_points(self.discount_bps)
        if reduction.minor >= price.minor:
            return Money.zero(price.currency)
        return price - reduction

    @property
    def percent_off(self) -> float:
        """For display only. Never used in a calculation — the basis points are."""
        return self.discount_bps / 100
