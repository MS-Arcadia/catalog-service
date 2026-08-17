"""PostgreSQL repositories.

Each one implements a protocol from ``app/application/ports.py`` and does two jobs:
run the query, and translate between rows and domain objects. Nothing else — no
business rules leak down here, which is what keeps them swappable and the domain
testable.

The session comes from ``platform.db.current_session``, which the unit of work sets for
the duration of a transaction. That keeps a use case's signature about its domain
instead of threading a session down through four layers.
"""

from __future__ import annotations

from sqlalchemy import Select, func, select

from app.adapters.outbound.models import (
    GameMediaRow,
    GameRow,
    GameVersionRow,
    OwnershipRow,
    PromotionRow,
    ReviewRow,
)
from app.domain.game import (
    Game,
    GameMedia,
    GameState,
    GameVersion,
    MediaKind,
    ReviewDecision,
    ReviewRecord,
)
from app.domain.ownership import Ownership, OwnershipStatus
from app.domain.promotion import Promotion, PromotionState
from app.platform import errors
from app.platform.db import current_session
from app.platform.money import Money

# --- mapping -------------------------------------------------------------


def _money(minor: int | None, currency: str | None) -> Money | None:
    if minor is None or not currency:
        return None
    return Money(minor, currency)


def _to_game(row: GameRow) -> Game:
    return Game(
        id=row.id,
        developer_id=row.developer_id,
        title=row.title,
        description=row.description,
        min_requirements=row.min_requirements,
        state=GameState(row.state),
        genres=list(row.genres or []),
        tags=list(row.tags or []),
        suggested_price=_money(row.suggested_price_minor, row.suggested_price_currency),
        final_price=_money(row.final_price_minor, row.final_price_currency),
        versions=[
            GameVersion(
                id=v.id,
                version=v.version,
                file_ref=v.file_ref,
                size_bytes=v.size_bytes,
                uploaded_at=v.uploaded_at,
                notes=v.notes,
            )
            for v in row.versions
        ],
        media=[
            GameMedia(id=m.id, kind=MediaKind(m.kind), media_ref=m.media_ref, position=m.position)
            for m in row.media
        ],
        reviews=[
            ReviewRecord(
                id=r.id,
                support_id=r.support_id,
                decision=ReviewDecision(r.decision),
                note=r.note,
                at=r.at,
                appealed=r.appealed,
                appeal_note=r.appeal_note,
            )
            for r in row.reviews
        ],
        promotions=[
            Promotion(
                id=p.id,
                game_id=p.game_id,
                discount_bps=p.discount_bps,
                state=PromotionState(p.state),
                starts_at=p.starts_at,
                ends_at=p.ends_at,
                proposed_by=p.proposed_by,
                festival_id=p.festival_id,
                note=p.note,
                decided_by=p.decided_by,
                decision_note=p.decision_note,
                created_at=p.created_at,
                decided_at=p.decided_at,
            )
            for p in row.promotions
        ],
        created_at=row.created_at,
        updated_at=row.updated_at,
        published_at=row.published_at,
        withdrawn_at=row.withdrawn_at,
        withdrawal_reason=row.withdrawal_reason,
        release_at=row.release_at,
        version=row.version,
    )


def _to_ownership(row: OwnershipRow) -> Ownership:
    return Ownership(
        id=row.id,
        game_id=row.game_id,
        owner_id=row.owner_id,
        order_id=row.order_id,
        status=OwnershipStatus(row.status),
        granted_at=row.granted_at,
        revoked_at=row.revoked_at,
        gifted_by=row.gifted_by,
    )


# --- repositories --------------------------------------------------------


class PostgresGameRepository:
    async def add(self, game: Game) -> None:
        session = current_session()
        session.add(self._new_row(game))
        await session.flush()

    async def get(self, game_id: str) -> Game | None:
        session = current_session()
        row = await session.get(GameRow, game_id)
        return _to_game(row) if row is not None else None

    async def get_for_update(self, game_id: str) -> Game | None:
        session = current_session()
        row = (
            await session.execute(select(GameRow).where(GameRow.id == game_id).with_for_update())
        ).scalar_one_or_none()
        if row is None:
            return None
        # The lock is on the games row only; the children are loaded after it is held,
        # so nothing can add a version between the lock and the read.
        await session.refresh(row, ["versions", "media", "reviews", "promotions"])
        return _to_game(row)

    async def save(self, game: Game) -> None:
        """Write the aggregate back, children included.

        The child collections are replaced rather than diffed. They are small — a
        handful of versions and screenshots — and a diff here would be code whose only
        purpose is to avoid writes that cost nothing.
        """
        session = current_session()
        row = await session.get(GameRow, game.id)
        if row is None:
            raise errors.not_found(f"game {game.id} was not found")

        expected = game.version
        if row.version != expected:
            raise errors.conflict(
                f"game {game.id} was modified by another request; retry",
                reason="CONCURRENT_MODIFICATION",
            )

        row.title = game.title
        row.description = game.description
        row.min_requirements = game.min_requirements
        row.state = str(game.state)
        row.genres = list(game.genres)
        row.tags = list(game.tags)
        row.suggested_price_minor = game.suggested_price.minor if game.suggested_price else None
        row.suggested_price_currency = (
            game.suggested_price.currency if game.suggested_price else None
        )
        row.final_price_minor = game.final_price.minor if game.final_price else None
        row.final_price_currency = game.final_price.currency if game.final_price else None
        row.published_at = game.published_at
        row.withdrawn_at = game.withdrawn_at
        row.withdrawal_reason = game.withdrawal_reason
        row.release_at = game.release_at
        if game.updated_at is not None:
            row.updated_at = game.updated_at
        row.version = expected + 1
        game.version = row.version

        self._sync_children(row, game)
        await session.flush()

    async def list_published(
        self, *, limit: int, offset: int, genre: str = "", search: str = ""
    ) -> tuple[list[Game], int]:
        stmt = select(GameRow).where(GameRow.state == str(GameState.PUBLISHED))
        if genre:
            stmt = stmt.where(GameRow.genres.any(genre.lower()))
        if search:
            # ILIKE with a leading wildcard cannot use a b-tree index. That is accepted
            # here: real text search belongs to the Search service and Elasticsearch,
            # and this is the fallback for a direct catalogue call.
            stmt = stmt.where(GameRow.title.ilike(f"%{search}%"))
        stmt = stmt.order_by(GameRow.published_at.desc().nulls_last(), GameRow.id)
        return await self._page(stmt, limit=limit, offset=offset)

    async def list_for_developer(
        self, developer_id: str, *, limit: int, offset: int, state: GameState | None = None
    ) -> tuple[list[Game], int]:
        stmt = select(GameRow).where(GameRow.developer_id == developer_id)
        if state is not None:
            stmt = stmt.where(GameRow.state == str(state))
        stmt = stmt.order_by(GameRow.created_at.desc(), GameRow.id)
        return await self._page(stmt, limit=limit, offset=offset)

    async def list_for_review(self, *, limit: int, offset: int) -> tuple[list[Game], int]:
        """The Support queue: everything waiting on a human.

        Ordered oldest-first, so the queue is fair rather than a stack where an old
        submission is never reached.
        """
        waiting = [
            str(GameState.SUBMITTED),
            str(GameState.IN_REVIEW),
            str(GameState.APPEALED),
            str(GameState.PRICED),
        ]
        stmt = (
            select(GameRow)
            .where(GameRow.state.in_(waiting))
            .order_by(GameRow.updated_at.asc(), GameRow.id)
        )
        return await self._page(stmt, limit=limit, offset=offset)

    # --- internals -------------------------------------------------------

    async def _page(self, stmt: Select, *, limit: int, offset: int) -> tuple[list[Game], int]:
        session = current_session()
        total = int(
            (
                await session.execute(
                    select(func.count()).select_from(stmt.order_by(None).subquery())
                )
            ).scalar()
            or 0
        )
        rows = (await session.execute(stmt.limit(limit).offset(offset))).scalars().all()
        return [_to_game(r) for r in rows], total

    @staticmethod
    def _new_row(game: Game) -> GameRow:
        row = GameRow(
            id=game.id,
            developer_id=game.developer_id,
            title=game.title,
            description=game.description,
            min_requirements=game.min_requirements,
            state=str(game.state),
            genres=list(game.genres),
            tags=list(game.tags),
            suggested_price_minor=game.suggested_price.minor if game.suggested_price else None,
            suggested_price_currency=(
                game.suggested_price.currency if game.suggested_price else None
            ),
            final_price_minor=game.final_price.minor if game.final_price else None,
            final_price_currency=game.final_price.currency if game.final_price else None,
            published_at=game.published_at,
            withdrawn_at=game.withdrawn_at,
            withdrawal_reason=game.withdrawal_reason,
            release_at=game.release_at,
            version=0,
        )
        if game.created_at is not None:
            row.created_at = game.created_at
        if game.updated_at is not None:
            row.updated_at = game.updated_at
        PostgresGameRepository._sync_children(row, game)
        return row

    @staticmethod
    def _sync_children(row: GameRow, game: Game) -> None:
        row.versions = [
            GameVersionRow(
                id=v.id,
                game_id=game.id,
                version=v.version,
                file_ref=v.file_ref,
                size_bytes=v.size_bytes,
                notes=v.notes,
                uploaded_at=v.uploaded_at,
            )
            for v in game.versions
        ]
        row.media = [
            GameMediaRow(
                id=m.id,
                game_id=game.id,
                kind=str(m.kind),
                media_ref=m.media_ref,
                position=index,
            )
            for index, m in enumerate(game.media)
        ]
        row.reviews = [
            ReviewRow(
                id=r.id,
                game_id=game.id,
                support_id=r.support_id,
                decision=str(r.decision),
                note=r.note,
                appealed=r.appealed,
                appeal_note=r.appeal_note,
                at=r.at,
            )
            for r in game.reviews
        ]
        row.promotions = [
            PromotionRow(
                id=p.id,
                game_id=game.id,
                discount_bps=p.discount_bps,
                state=str(p.state),
                starts_at=p.starts_at,
                ends_at=p.ends_at,
                proposed_by=p.proposed_by,
                festival_id=p.festival_id,
                note=p.note,
                decided_by=p.decided_by,
                decision_note=p.decision_note,
                decided_at=p.decided_at,
                **({"created_at": p.created_at} if p.created_at is not None else {}),
            )
            for p in game.promotions
        ]


class PostgresOwnershipRepository:
    async def add(self, ownership: Ownership) -> None:
        session = current_session()
        session.add(
            OwnershipRow(
                id=ownership.id,
                game_id=ownership.game_id,
                owner_id=ownership.owner_id,
                order_id=ownership.order_id,
                status=str(ownership.status),
                gifted_by=ownership.gifted_by,
                granted_at=ownership.granted_at,
                revoked_at=ownership.revoked_at,
            )
        )
        await session.flush()

    async def find(self, *, game_id: str, owner_id: str) -> Ownership | None:
        session = current_session()
        row = (
            await session.execute(
                select(OwnershipRow).where(
                    OwnershipRow.game_id == game_id, OwnershipRow.owner_id == owner_id
                )
            )
        ).scalar_one_or_none()
        return _to_ownership(row) if row is not None else None

    async def find_for_update(self, *, game_id: str, owner_id: str) -> Ownership | None:
        session = current_session()
        row = (
            await session.execute(
                select(OwnershipRow)
                .where(OwnershipRow.game_id == game_id, OwnershipRow.owner_id == owner_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        return _to_ownership(row) if row is not None else None

    async def find_by_order(self, order_id: str) -> Ownership | None:
        session = current_session()
        row = (
            await session.execute(select(OwnershipRow).where(OwnershipRow.order_id == order_id))
        ).scalar_one_or_none()
        return _to_ownership(row) if row is not None else None

    async def save(self, ownership: Ownership) -> None:
        session = current_session()
        row = await session.get(OwnershipRow, ownership.id)
        if row is None:
            raise errors.not_found(f"ownership {ownership.id} was not found")
        row.status = str(ownership.status)
        row.order_id = ownership.order_id
        row.gifted_by = ownership.gifted_by
        row.granted_at = ownership.granted_at
        row.revoked_at = ownership.revoked_at
        await session.flush()

    async def list_for_owner(
        self, owner_id: str, *, limit: int, offset: int, active_only: bool = True
    ) -> tuple[list[Ownership], int]:
        session = current_session()
        stmt = select(OwnershipRow).where(OwnershipRow.owner_id == owner_id)
        if active_only:
            stmt = stmt.where(OwnershipRow.status == str(OwnershipStatus.ACTIVE))
        stmt = stmt.order_by(OwnershipRow.granted_at.desc(), OwnershipRow.id)

        total = int(
            (
                await session.execute(
                    select(func.count()).select_from(stmt.order_by(None).subquery())
                )
            ).scalar()
            or 0
        )
        rows = (await session.execute(stmt.limit(limit).offset(offset))).scalars().all()
        return [_to_ownership(r) for r in rows], total

    async def count_active_for_game(self, game_id: str) -> int:
        session = current_session()
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OwnershipRow)
                    .where(
                        OwnershipRow.game_id == game_id,
                        OwnershipRow.status == str(OwnershipStatus.ACTIVE),
                    )
                )
            ).scalar()
            or 0
        )
