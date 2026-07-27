"""Request and response shapes for the application layer.

These are separate from the domain on purpose. A ``Game`` has behaviour and
invariants; a ``GameView`` is a flat projection safe to serialise. Without the split,
adding a field to a JSON response quietly changes an aggregate, and a client's shape
starts driving the domain model.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.game import Game, GameState, MediaKind
from app.domain.ownership import Ownership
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
    versions: list[VersionView] = Field(default_factory=list)
    media: list[MediaView] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None

    @classmethod
    def of(cls, game: Game) -> GameView:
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

    @classmethod
    def of(cls, game: Game) -> GameDetailView:  # type: ignore[override]
        base = GameView.of(game).model_dump()
        return cls(
            **base,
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
    price: MoneyView | None = None
    already_owned: bool = False
    reason: str = ""


def money_response(value: Money | None) -> dict[str, Any] | None:
    return value.to_wire() if value is not None else None
