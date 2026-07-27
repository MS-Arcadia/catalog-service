"""SQLAlchemy tables.

Deliberately separate from the domain classes. A ``Game`` in ``app/domain`` has
invariants and no idea a database exists; these are rows. The repositories map between
them, which costs a little code and buys the thing clean architecture is for: the
publishing rules cannot be quietly reshaped by what is convenient to store.

Money is stored as two columns — an integer minor amount and a currency code — for the
same reason it is an integer in the domain. A ``NUMERIC`` would invite somebody to
average it.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.platform.db import Base


class GameRow(Base):
    __tablename__ = "games"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    developer_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    min_requirements: Mapped[str] = mapped_column(Text, nullable=False, default="")
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    genres: Mapped[list[str]] = mapped_column(ARRAY(String(50)), nullable=False, default=list)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(50)), nullable=False, default=list)

    suggested_price_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    suggested_price_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    final_price_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    final_price_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawal_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    release_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Optimistic concurrency. Two writers who both read version 3 cannot both write
    # version 4: the second update matches no row and is retried or reported.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    versions: Mapped[list[GameVersionRow]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="GameVersionRow.uploaded_at",
    )
    media: Mapped[list[GameMediaRow]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="GameMediaRow.position",
    )
    reviews: Mapped[list[ReviewRow]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="ReviewRow.at",
    )
    promotions: Mapped[list[PromotionRow]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="PromotionRow.created_at",
    )

    __table_args__ = (
        Index("ix_games_state_published_at", "state", "published_at"),
        Index("ix_games_developer_state", "developer_id", "state"),
    )


class GameVersionRow(Base):
    __tablename__ = "game_versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("games.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    file_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    game: Mapped[GameRow] = relationship(back_populates="versions")

    __table_args__ = (UniqueConstraint("game_id", "version", name="uq_game_version"),)


class GameMediaRow(Base):
    __tablename__ = "game_media"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("games.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    media_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    game: Mapped[GameRow] = relationship(back_populates="media")


class ReviewRow(Base):
    __tablename__ = "review_workflow"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("games.id", ondelete="CASCADE"), nullable=False, index=True
    )
    support_id: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    appealed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    appeal_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    game: Mapped[GameRow] = relationship(back_populates="reviews")


class OwnershipRow(Base):
    __tablename__ = "ownerships"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    gifted_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # One entitlement row per user per game, enforced by the database rather than by
        # the application remembering to check. This is what makes a concurrent
        # double-grant impossible instead of merely unlikely.
        UniqueConstraint("game_id", "owner_id", name="uq_ownership_game_owner"),
        # The saga's idempotency key. A repeated GrantOwnershipCommand finds the row
        # rather than creating a second entitlement.
        UniqueConstraint("order_id", name="uq_ownership_order"),
        Index("ix_ownerships_owner_status", "owner_id", "status"),
    )


class PromotionRow(Base):
    """A proposed or agreed discount.

    A row with a state rather than a column on `games`, because requirement 1.9 needs Support
    to propose and the developer to approve — and because a promotion has a window, so "what
    does this cost" is a question about a moment rather than a stored number.
    """

    __tablename__ = "promotions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    game_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("games.id", ondelete="CASCADE"), nullable=False, index=True
    )
    discount_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    proposed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    festival_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    decided_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    game: Mapped[GameRow] = relationship(back_populates="promotions")
