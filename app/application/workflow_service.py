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
    OpenPreordersRequest,
    PriceRequest,
    PromotionDecisionRequest,
    ProposePromotionRequest,
    ReviewRequest,
    WithdrawRequest,
)
from app.application.ports import Clock, EventPublisher, GameRepository, IdFactory
from app.domain.game import Game
from app.domain.promotion import Promotion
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
        return GameDetailView.of(game, now=self._clock.now())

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
        return GameDetailView.of(game, now=self._clock.now())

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
        return GameDetailView.of(game, now=self._clock.now())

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
        return GameDetailView.of(game, now=self._clock.now())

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
        return GameDetailView.of(game, now=self._clock.now())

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
        return GameDetailView.of(game, now=self._clock.now())

    async def accept_price(self, *, game_id: str, developer_id: str) -> GameDetailView:
        """The developer takes Support's suggestion. Staff still have to publish."""
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.accept_price(now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_PRICE_SET,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "final_price": game.final_price.to_wire() if game.final_price else None,
                    "suggested_price": (
                        game.suggested_price.to_wire() if game.suggested_price else None
                    ),
                    "accepted_suggestion": True,
                    "state": str(game.state),
                },
            )
        return GameDetailView.of(game, now=self._clock.now())

    async def reject_price(
        self, *, game_id: str, developer_id: str, request: PriceRequest
    ) -> GameDetailView:
        """The developer refuses the suggestion and names their own price."""
        price = self._money(request)
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.reject_price(price, now=self._clock.now())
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
                    "accepted_suggestion": False,
                    "state": str(game.state),
                },
            )
        return GameDetailView.of(game, now=self._clock.now())

    async def set_final_price(
        self, *, game_id: str, developer_id: str, request: PriceRequest
    ) -> GameDetailView:
        """Change the price of a listing that is already on sale."""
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
        return GameDetailView.of(game, now=self._clock.now())

    async def publish(self, *, game_id: str, staff_id: str) -> GameDetailView:
        async with self._uow.begin() as session:
            game = await self._load(game_id)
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
                    "published_by": staff_id,
                    "published_at": game.published_at.isoformat() if game.published_at else None,
                },
            )
        return GameDetailView.of(game, now=self._clock.now())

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

    # --- taking a game off sale ------------------------------------------

    async def withdraw(
        self, *, game_id: str, actor_id: str, is_staff: bool, request: WithdrawRequest
    ) -> GameDetailView:
        """Stop selling a game.

        Either the developer or staff may do this — a developer retiring a title and Support
        acting on a report are the same operation, and which it was is recorded in the event
        rather than encoded in two endpoints.

        Existing owners keep their entitlement. They paid for it.
        """
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            if not is_staff:
                game.assert_developer(actor_id)
            game.withdraw(reason=request.reason, now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_WITHDRAWN,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "withdrawn_by": actor_id,
                    "by_staff": is_staff,
                    "reason": game.withdrawal_reason,
                },
            )
        return GameDetailView.of(game, now=self._clock.now())

    async def relist(self, *, game_id: str, developer_id: str) -> GameDetailView:
        """Put a withdrawn game back on sale.

        The developer's call, even where Support withdrew it: Support's remedy for content it
        objects to is to withdraw it again, not to hold the listing hostage.
        """
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.relist(now=self._clock.now())
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_RELISTED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "final_price": game.final_price.to_wire() if game.final_price else None,
                },
            )
        return GameDetailView.of(game, now=self._clock.now())

    # --- promotions -------------------------------------------------------

    async def propose_promotion(
        self, *, game_id: str, support_id: str, request: ProposePromotionRequest
    ) -> GameDetailView:
        """Support proposes a discount. Requirement 1.9.

        Nothing changes for a buyer yet. The developer's approval is the second half of the
        requirement, and a promotion that skipped it would be a price change made without the
        person whose income it reduces.
        """
        now = self._clock.now()
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            promotion = Promotion.propose(
                promotion_id=self._new_id(),
                game_id=game.id,
                discount_bps=request.discount_bps,
                starts_at=request.starts_at,
                ends_at=request.ends_at,
                proposed_by=support_id,
                festival_id=request.festival_id,
                note=request.note,
                now=now,
            )
            game.add_promotion(promotion)
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.PROMOTION_PROPOSED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload=_promotion_payload(game, promotion),
            )
        return GameDetailView.of(game, now=now)

    async def decide_promotion(
        self,
        *,
        game_id: str,
        promotion_id: str,
        developer_id: str,
        approve: bool,
        request: PromotionDecisionRequest,
    ) -> GameDetailView:
        """The developer's decision on a proposed promotion."""
        now = self._clock.now()
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            promotion = game.promotion(promotion_id)

            if approve:
                promotion.approve(developer_id=developer_id, now=now)
                event_type = ev.PROMOTION_APPROVED
            else:
                promotion.reject(developer_id=developer_id, note=request.note, now=now)
                event_type = ev.PROMOTION_REJECTED

            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=event_type,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload=_promotion_payload(game, promotion),
            )
        return GameDetailView.of(game, now=now)

    async def cancel_promotion(
        self, *, game_id: str, promotion_id: str, actor_id: str, is_staff: bool
    ) -> GameDetailView:
        """End a promotion early.

        Either side may cancel: whoever notices a discount is wrong should be able to stop it.
        Cancelling one that has already ended changes nothing and is not an error.
        """
        now = self._clock.now()
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            if not is_staff:
                game.assert_developer(actor_id)
            promotion = game.promotion(promotion_id)

            if promotion.cancel(cancelled_by=actor_id, now=now):
                await self._games.save(game)
                await self._publisher.enqueue(
                    session,
                    event_type=ev.PROMOTION_CANCELLED,
                    aggregate_type=ev.AGGREGATE_GAME,
                    aggregate_id=game.id,
                    payload=_promotion_payload(game, promotion),
                )
        return GameDetailView.of(game, now=now)

    # --- pre-orders -------------------------------------------------------

    async def open_preorders(
        self, *, game_id: str, developer_id: str, request: OpenPreordersRequest
    ) -> GameDetailView:
        """Let people buy the game before it is playable. Requirement 1.5."""
        now = self._clock.now()
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.open_preorders(release_at=request.release_at, now=now)
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.PREORDERS_OPENED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "title": game.title,
                    "final_price": game.final_price.to_wire() if game.final_price else None,
                    "release_at": game.release_at.isoformat() if game.release_at else None,
                },
            )
        return GameDetailView.of(game, now=now)

    async def release(self, *, game_id: str, developer_id: str) -> GameDetailView:
        """Release a pre-ordered game.

        Publishes `GameReleased`, which the order service consumes to capture the holds it
        placed. A distinct event from `GamePublished` so that capturing is triggered by exactly
        one thing and a normal launch cannot set it off.
        """
        now = self._clock.now()
        async with self._uow.begin() as session:
            game = await self._load(game_id)
            game.assert_developer(developer_id)
            game.release(now=now)
            await self._games.save(game)

            price = game.price_for_sale(now)
            payload = {
                "game_id": game.id,
                "developer_id": game.developer_id,
                "title": game.title,
                "final_price": game.final_price.to_wire() if game.final_price else None,
                "effective_price": price.to_wire(),
                "released_at": now.isoformat(),
            }
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_RELEASED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload=payload,
            )
            # Also published, so Search and the read-models treat a release the same as any
            # other game going on sale rather than needing to know about pre-orders.
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_PUBLISHED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={**payload, "published_at": now.isoformat()},
            )
        return GameDetailView.of(game, now=now)


def _promotion_payload(game, promotion) -> dict:
    """What a promotion event carries.

    The effective price is included so a consumer — Search, or a storefront cache — does not
    have to reimplement the discount arithmetic and eventually round it differently.
    """
    effective = None
    if game.final_price is not None and promotion.state.value == "ACTIVE":
        effective = promotion.apply_to(game.final_price).to_wire()
    return {
        "game_id": game.id,
        "developer_id": game.developer_id,
        "title": game.title,
        "promotion_id": promotion.id,
        "state": str(promotion.state),
        "discount_bps": promotion.discount_bps,
        "starts_at": promotion.starts_at.isoformat(),
        "ends_at": promotion.ends_at.isoformat(),
        "festival_id": promotion.festival_id,
        "list_price": game.final_price.to_wire() if game.final_price else None,
        "effective_price": effective,
        "proposed_by": promotion.proposed_by,
        "decided_by": promotion.decided_by,
    }
