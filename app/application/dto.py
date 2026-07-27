"""Request and response shapes for the application layer.

These are separate from the domain on purpose. A ``Game`` has behaviour and
invariants; a ``GameView`` is a flat projection safe to serialise. Without the split,
adding a field to a JSON response quietly changes an aggregate, and a client's shape
starts driving the domain model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.game import Game, GameState, MediaKind
from app.domain.ownership import Ownership
from app.domain.promotion import Promotion
from app.platform.money import Money


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class MoneyView(BaseModel):
    """Money on the wire.

    ``amount_minor`` is a string, matching the wallet service, because a JavaScript
    client truncates integers above 2**53 without saying so.
    """

    amount_minor: str
    currency: str

    @classmethod
    def of(cls, money: Money | None) -> MoneyView | None:
        if money is None:
            return None
        return cls(amount_minor=str(money.minor), currency=money.currency)


# --- requests ------------------------------------------------------------


class RegisterGameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10_000)
    min_requirements: str = Field(default="", max_length=4_000)
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class UpdateGameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10_000)
    min_requirements: str | None = Field(default=None, max_length=4_000)
    genres: list[str] | None = None
    tags: list[str] | None = None


class AddVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=50)
    # An id from the media service, not a URL. Catalog never stores bytes.
    file_ref: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=2_000)


class AddMediaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: MediaKind
    media_ref: str = Field(min_length=1, max_length=128)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Optional on approval, mandatory on rejection — enforced in the domain, where the
    # rule belongs, rather than by two different request models.
    note: str = Field(default="", max_length=2_000)


class AppealRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=1, max_length=2_000)


class PriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_minor: int = Field(ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)


# --- responses -----------------------------------------------------------


class PromotionView(BaseModel):
    id: str
    game_id: str
    discount_bps: int
    percent_off: float
    state: str
    starts_at: datetime
    ends_at: datetime
    live: bool
    proposed_by: str
    festival_id: str = ""
    note: str = ""
    decided_by: str = ""
    decision_note: str = ""
    created_at: datetime | None = None
    decided_at: datetime | None = None

    @classmethod
    def of(cls, promotion: Promotion, *, now: datetime) -> PromotionView:
        return cls(
            id=promotion.id,
            game_id=promotion.game_id,
            discount_bps=promotion.discount_bps,
            percent_off=promotion.percent_off,
            state=str(promotion.state),
            starts_at=promotion.starts_at,
            ends_at=promotion.ends_at,
            live=promotion.is_live_at(now),
            proposed_by=promotion.proposed_by,
            festival_id=promotion.festival_id,
            note=promotion.note,
            decided_by=promotion.decided_by,
            decision_note=promotion.decision_note,
            created_at=promotion.created_at,
            decided_at=promotion.decided_at,
        )


class VersionView(BaseModel):
    id: str
    version: str
    file_ref: str
    size_bytes: int
    uploaded_at: datetime
    notes: str = ""


class MediaView(BaseModel):
    id: str
    kind: MediaKind
    media_ref: str
    position: int


class ReviewView(BaseModel):
    id: str
    support_id: str
    decision: str
    note: str
    at: datetime
    appealed: bool
    appeal_note: str = ""


class GameView(BaseModel):
    id: str
    developer_id: str
    title: str
    description: str
    min_requirements: str
    state: GameState
    genres: list[str]
    tags: list[str]
    suggested_price: MoneyView | None = None
    final_price: MoneyView | None = None
    teaser_ref: str = ""
    # What a buyer would pay right now, discount included, and the promotion responsible.
    # Separate from final_price so a storefront can show one struck through the other.
    effective_price: MoneyView | None = None
    discount_bps: int = 0
    withdrawn_at: datetime | None = None
    withdrawal_reason: str = ""
    release_at: datetime | None = None
    versions: list[VersionView] = Field(default_factory=list)
    media: list[MediaView] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None

    @classmethod
    def of(cls, game: Game, *, now: datetime | None = None) -> GameView:
        """Project a game for a client.

        ``now`` decides whether a promotion is live, so it is passed rather than read: the
        effective price is a function of time, and a view that quietly used the wall clock
        would be untestable and would disagree with whatever the order service was told.
        """
        moment = now or datetime.now(UTC)
        promotion = game.live_promotion(moment)
        effective = game.final_price
        if promotion is not None and game.final_price is not None:
            effective = promotion.apply_to(game.final_price)

        return cls(
            id=game.id,
            developer_id=game.developer_id,
            title=game.title,
            description=game.description,
            min_requirements=game.min_requirements,
            state=game.state,
            genres=list(game.genres),
            tags=list(game.tags),
            suggested_price=MoneyView.of(game.suggested_price),
            final_price=MoneyView.of(game.final_price),
            teaser_ref=game.teaser_ref,
            effective_price=MoneyView.of(effective),
            discount_bps=promotion.discount_bps if promotion else 0,
            withdrawn_at=game.withdrawn_at,
            withdrawal_reason=game.withdrawal_reason,
            release_at=game.release_at,
            versions=[
                VersionView(
                    id=v.id,
                    version=v.version,
                    file_ref=v.file_ref,
                    size_bytes=v.size_bytes,
                    uploaded_at=v.uploaded_at,
                    notes=v.notes,
                )
                for v in game.versions
            ],
            media=[
                MediaView(id=m.id, kind=m.kind, media_ref=m.media_ref, position=m.position)
                for m in game.media
            ],
            created_at=game.created_at,
            updated_at=game.updated_at,
            published_at=game.published_at,
        )


class GameDetailView(GameView):
    """A game plus its review history.

    Only the developer and staff see this: the review notes are an internal
    conversation, and a rejection reason on a public endpoint would be a leak.
    """

    reviews: list[ReviewView] = Field(default_factory=list)
    promotions: list[PromotionView] = Field(default_factory=list)

    @classmethod
    def of(cls, game: Game, *, now: datetime | None = None) -> GameDetailView:  # type: ignore[override]
        moment = now or datetime.now(UTC)
        base = GameView.of(game, now=moment).model_dump()
        return cls(
            **base,
            promotions=[PromotionView.of(p, now=moment) for p in game.promotions],
            reviews=[
                ReviewView(
                    id=r.id,
                    support_id=r.support_id,
                    decision=str(r.decision),
                    note=r.note,
                    at=r.at,
                    appealed=r.appealed,
                    appeal_note=r.appeal_note,
                )
                for r in game.reviews
            ],
        )


class OwnershipView(BaseModel):
    id: str
    game_id: str
    owner_id: str
    order_id: str
    status: str
    granted_at: datetime | None = None
    revoked_at: datetime | None = None
    gifted_by: str = ""

    @classmethod
    def of(cls, ownership: Ownership) -> OwnershipView:
        return cls(
            id=ownership.id,
            game_id=ownership.game_id,
            owner_id=ownership.owner_id,
            order_id=ownership.order_id,
            status=str(ownership.status),
            granted_at=ownership.granted_at,
            revoked_at=ownership.revoked_at,
            gifted_by=ownership.gifted_by,
        )


class SaleabilityView(BaseModel):
    """What the order service asks for before starting a purchase.

    One call answers "may this be sold, at what price, and does the buyer already own
    it", so the saga cannot start from a half-checked picture.
    """

    game_id: str
    title: str
    developer_id: str
    purchasable: bool
    # What the buyer will be charged, discount included. This is the number the order service
    # builds the order from.
    price: MoneyView | None = None
    # The undiscounted price, so a storefront can show it struck through. Never used for a
    # calculation.
    list_price: MoneyView | None = None
    discount_bps: int = 0
    promotion_ends_at: datetime | None = None
    # A pre-order commits money now for an entitlement granted at release. The order service
    # holds funds rather than debiting them when this is true.
    preorder: bool = False
    release_at: datetime | None = None
    already_owned: bool = False
    reason: str = ""


def money_response(value: Money | None) -> dict[str, Any] | None:
    return value.to_wire() if value is not None else None


# --- promotions ----------------------------------------------------------


class ProposePromotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Basis points off, not a percentage: 2000 is 20%, 10000 makes the game free. Integers
    # throughout, so there is no rounding argument about what "12.5% off" means.
    discount_bps: int = Field(ge=1, le=10_000)
    starts_at: datetime
    ends_at: datetime
    # The Festival service's id, if this belongs to one. Opaque to the catalog.
    festival_id: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=2_000)


class PromotionDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=2_000)


class WithdrawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=2_000)


class OpenPreordersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # When the game becomes playable. Required and in the future: a pre-order commits money
    # against a date, and without one there is nothing to commit to.
    release_at: datetime
