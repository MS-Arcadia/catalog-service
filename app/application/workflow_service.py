"""The publishing workflow: submit, review, appeal, price, publish.

Every step here publishes an event, because every step is something another service or
another person is waiting on. A developer wants to know the outcome of a review; the
notification service turns that into a message. That is why `GameRejected` carries the
note: without it the notification would say only "rejected", and the developer would
have to come and look.
"""

from __future__ import annotations

import logging

from app.application import events as ev
from app.application.dto import (
    AppealRequest,
    GameDetailView,
    PriceRequest,
    ReviewRequest,
)
from app.application.ports import Clock, EventPublisher, GameRepository, IdFactory
from app.domain.game import Game
from app.platform import errors
from app.platform.db import UnitOfWork
from app.platform.money import Money, MoneyError

logger = logging.getLogger(__name__)


class WorkflowService:
    def __init__(
        self,
        *,
        uow: UnitOfWork,
        games: GameRepository,
        publisher: EventPublisher,
        clock: Clock,
        new_id: IdFactory,
        currency: str,
    ) -> None:
        self._uow = uow
        self._games = games
        self._publisher = publisher
        self._clock = clock
        self._new_id = new_id
        self._currency = currency

    async def submit(self, *, game_id: str, developer_id: str) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.submit(now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_SUBMITTED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "version_count": len(game.versions),
                },
            )
        return GameDetailView.of(game)

    async def start_review(self, *, game_id: str, support_id: str) -> GameDetailView:
        """Claim a game for review.

        A separate step from approving so that a queue of games shows what is already
        being looked at, and two reviewers do not independently work the same title.
        """
        async with self._uow.begin():
            game = await self._load(game_id)
            game.start_review(now=self._clock.now())
            await self._games.save(game)
            logger.info("review started", extra={"game_id": game.id, "support_id": support_id})
        return GameDetailView.of(game)

    async def approve(
        self, *, game_id: str, support_id: str, request: ReviewRequest
    ) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            record = game.approve(
                review_id=self._new_id(),
                support_id=support_id,
                note=request.note,
                now=self._clock.now(),
            )
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_APPROVED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "support_id": support_id,
                    "note": record.note,
                },
            )
        return GameDetailView.of(game)

    async def reject(
        self, *, game_id: str, support_id: str, request: ReviewRequest
    ) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            record = game.reject(
                review_id=self._new_id(),
                support_id=support_id,
                note=request.note,
                now=self._clock.now(),
            )
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_REJECTED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "support_id": support_id,
                    # The reason travels with the event so the developer's notification
                    # is actionable on its own.
                    "note": record.note,
                    "appealable": True,
                },
            )
        return GameDetailView.of(game)

    async def appeal(
        self, *, game_id: str, developer_id: str, request: AppealRequest
    ) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.appeal(note=request.note, now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_APPEALED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "note": request.note,
                },
            )
        return GameDetailView.of(game)

    async def suggest_price(
        self, *, game_id: str, support_id: str, request: PriceRequest
    ) -> GameDetailView:
        price = self._money(request)
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.suggest_price(price, now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_PRICE_SUGGESTED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "support_id": support_id,
                    "suggested_price": price.to_wire(),
                },
            )
        return GameDetailView.of(game)

    async def set_final_price(
        self, *, game_id: str, developer_id: str, request: PriceRequest
    ) -> GameDetailView:
        """The developer's price. Free to differ from Support's suggestion.

        Requirement 1.3 gives the developer the final say, so nothing here compares the
        two. The suggestion is kept alongside it, which is what makes the difference
        visible to whoever cares.
        """
        price = self._money(request)
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.set_final_price(price, now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_PRICE_SET,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "final_price": price.to_wire(),
                    "suggested_price": (
                        game.suggested_price.to_wire() if game.suggested_price else None
                    ),
                    "state": str(game.state),
                },
            )
        return GameDetailView.of(game)

    async def publish(self, *, game_id: str, developer_id: str) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.publish(now=self._clock.now())
            await self._games.save(game)
            price = game.final_price
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_PUBLISHED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "description": game.description,
                    "genres": list(game.genres),
                    "tags": list(game.tags),
                    "final_price": price.to_wire() if price else None,
                    "teaser_ref": game.teaser_ref,
                    "published_at": game.published_at.isoformat() if game.published_at else None,
                },
            )
        return GameDetailView.of(game)

    # --- internals -------------------------------------------------------

    async def _load(self, game_id: str) -> Game:
        game = await self._games.get_for_update(game_id)
        if game is None:
            raise errors.not_found(f"game {game_id} was not found")
        return game

    def _money(self, request: PriceRequest) -> Money:
        try:
            return Money(request.amount_minor, request.currency or self._currency)
        except MoneyError as exc:
            raise errors.invalid_argument(str(exc), reason="INVALID_MONEY") from exc
