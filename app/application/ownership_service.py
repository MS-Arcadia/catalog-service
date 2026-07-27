"""Ownership: the saga participant, and the questions other services ask about it.

This is the half of the service that another service drives. The order service sends
``GrantOwnershipCommand`` over Kafka and waits for ``OwnershipGranted`` before paying
the developer; on a refund it sends ``RevokeOwnershipCommand``. Two properties make
that safe:

* **Idempotent by order id.** Kafka delivers at least once, so the same grant command
  genuinely does arrive twice.
* **A reply every time.** A repeated command is answered again rather than silently
  ignored, because the reason it repeated is usually that the first reply was lost —
  and a saga waiting for a reply that will never come again is a purchase stuck
  forever.
"""

from __future__ import annotations

import logging

from app.application import events as ev
from app.application.dto import MoneyView, OwnershipView, Page, SaleabilityView
from app.application.ports import (
    Clock,
    EventPublisher,
    GameRepository,
    IdFactory,
    OwnershipRepository,
)
from app.domain.game import GameState
from app.domain.ownership import Ownership
from app.platform import errors
from app.platform.db import UnitOfWork

logger = logging.getLogger(__name__)


class OwnershipService:
    def __init__(
        self,
        *,
        uow: UnitOfWork,
        games: GameRepository,
        ownerships: OwnershipRepository,
        publisher: EventPublisher,
        clock: Clock,
        new_id: IdFactory,
    ) -> None:
        self._uow = uow
        self._games = games
        self._ownerships = ownerships
        self._publisher = publisher
        self._clock = clock
        self._new_id = new_id

    # --- saga participation ----------------------------------------------

    async def grant(
        self,
        *,
        order_id: str,
        game_id: str,
        owner_id: str,
        gifted_by: str = "",
        causation_id: str = "",
    ) -> None:
        """Grant an entitlement, or report why it could not be granted.

        Never raises for a business refusal. The order service is not sitting on a
        response — it is waiting for an event — so a refusal has to arrive as
        ``OwnershipGrantFailed``, which is what triggers the refund. Raising instead
        would dead-letter the command and leave a buyer charged for nothing.
        """
        now = self._clock.now()

        async with self._uow.begin() as session:
            existing = await self._ownerships.find_by_order(order_id)
            if existing is not None:
                # Already done. Reply again: the repeat almost always means the first
                # reply was lost, and the saga's own state guard makes a duplicate
                # reply harmless.
                logger.info(
                    "grant command repeated for an order already granted",
                    extra={"order_id": order_id, "game_id": game_id, "owner_id": owner_id},
                )
                await self._publish_granted(session, existing, causation_id=causation_id)
                return

            game = await self._games.get(game_id)
            if game is None:
                await self._publish_grant_failed(
                    session,
                    order_id=order_id,
                    game_id=game_id,
                    owner_id=owner_id,
                    reason="GAME_NOT_FOUND",
                    message=f"game {game_id} does not exist",
                    causation_id=causation_id,
                )
                return

            # Checked at grant time as well as at purchase time, because a game's state can
            # change in between.
            #
            # WITHDRAWN is accepted deliberately. A game taken off sale after somebody paid for
            # it must still reach them: they bought it while it was on sale, and refusing the
            # grant would take their money and give them nothing. Withdrawal stops *new*
            # purchases, which the pre-flight check handles.
            if game.state not in (GameState.PUBLISHED, GameState.WITHDRAWN):
                await self._publish_grant_failed(
                    session,
                    order_id=order_id,
                    game_id=game_id,
                    owner_id=owner_id,
                    reason="GAME_NOT_PUBLISHED",
                    message=f"game {game_id} is not published",
                    causation_id=causation_id,
                )
                return

            current = await self._ownerships.find_for_update(game_id=game_id, owner_id=owner_id)
            if current is not None and current.is_active:
                await self._publish_grant_failed(
                    session,
                    order_id=order_id,
                    game_id=game_id,
                    owner_id=owner_id,
                    reason="GAME_ALREADY_OWNED",
                    message=f"user {owner_id} already owns game {game_id}",
                    causation_id=causation_id,
                )
                return

            if current is not None:
                # Previously refunded, now bought again. Reuse the row so there is one
                # history per (user, game).
                current.restore(order_id=order_id, now=now)
                current.gifted_by = gifted_by
                await self._ownerships.save(current)
                ownership = current
            else:
                ownership = Ownership.grant(
                    ownership_id=self._new_id(),
                    game_id=game_id,
                    owner_id=owner_id,
                    order_id=order_id,
                    gifted_by=gifted_by,
                    now=now,
                )
                await self._ownerships.add(ownership)

            await self._publish_granted(session, ownership, causation_id=causation_id)

    async def revoke(self, *, order_id: str, causation_id: str = "") -> None:
        """Withdraw the entitlement an order granted.

        Driven by a refund, and by the saga's compensation path when a later step
        failed. Being asked to revoke something that was never granted is not an error:
        the compensation runs whether or not the grant got that far.
        """
        async with self._uow.begin() as session:
            ownership = await self._ownerships.find_by_order(order_id)
            if ownership is None:
                logger.info(
                    "revoke command for an order with no entitlement; nothing to do",
                    extra={"order_id": order_id},
                )
                await self._publisher.enqueue(
                    session,
                    event_type=ev.OWNERSHIP_REVOKED,
                    aggregate_type=ev.AGGREGATE_OWNERSHIP,
                    aggregate_id=order_id,
                    payload={
                        "order_id": order_id,
                        "game_id": "",
                        "owner_id": "",
                        "already_absent": True,
                    },
                    causation_id=causation_id,
                )
                return

            changed = ownership.revoke(now=self._clock.now())
            if changed:
                await self._ownerships.save(ownership)

            await self._publisher.enqueue(
                session,
                event_type=ev.OWNERSHIP_REVOKED,
                aggregate_type=ev.AGGREGATE_OWNERSHIP,
                aggregate_id=ownership.id,
                payload={
                    "ownership_id": ownership.id,
                    "order_id": order_id,
                    "game_id": ownership.game_id,
                    "owner_id": ownership.owner_id,
                    "already_absent": False,
                },
                causation_id=causation_id,
            )

    # --- queries ---------------------------------------------------------

    async def check_saleable(self, *, game_id: str, buyer_id: str) -> SaleabilityView:
        """Answer the order service's pre-flight question in one call.

        Price, publication state and existing ownership come back together so the saga
        cannot start from three answers taken at three different moments.
        """
        async with self._uow.read():
            game = await self._games.get(game_id)
            if game is None:
                raise errors.not_found(f"game {game_id} was not found")

            owned = False
            if buyer_id:
                existing = await self._ownerships.find(game_id=game_id, owner_id=buyer_id)
                owned = existing is not None and existing.is_active

        def refuse(reason: str) -> SaleabilityView:
            return SaleabilityView(
                game_id=game.id,
                title=game.title,
                developer_id=game.developer_id,
                purchasable=False,
                already_owned=owned,
                reason=reason,
            )

        if game.state is GameState.WITHDRAWN:
            return refuse("GAME_WITHDRAWN")
        if game.state not in (GameState.PUBLISHED, GameState.PREORDER):
            return refuse("GAME_NOT_PUBLISHED")
        if game.final_price is None:
            return refuse("FINAL_PRICE_NOT_SET")

        # The price the buyer will actually be charged, discount included. Asked once, here,
        # rather than letting the order service look the discount up separately — two lookups
        # at two moments is how a sale completes at a price nobody was offered.
        now = self._clock.now()
        price = game.price_for_sale(now)
        promotion = game.live_promotion(now)

        return SaleabilityView(
            game_id=game.id,
            title=game.title,
            developer_id=game.developer_id,
            purchasable=not owned,
            price=MoneyView.of(price),
            list_price=MoneyView.of(game.final_price),
            discount_bps=promotion.discount_bps if promotion else 0,
            promotion_ends_at=promotion.ends_at if promotion else None,
            # The order service branches on this: a pre-order holds funds instead of debiting
            # them, and captures at release. Returned here rather than inferred from the state
            # so the order service does not have to know the catalog's state machine.
            preorder=game.is_preorder,
            release_at=game.release_at,
            already_owned=owned,
            reason="GAME_ALREADY_OWNED" if owned else "",
        )

    async def library(
        self, *, owner_id: str, limit: int, offset: int, active_only: bool = True
    ) -> Page[OwnershipView]:
        async with self._uow.read():
            items, total = await self._ownerships.list_for_owner(
                owner_id, limit=limit, offset=offset, active_only=active_only
            )
        return Page(
            items=[OwnershipView.of(o) for o in items], total=total, limit=limit, offset=offset
        )

    async def owns(self, *, game_id: str, owner_id: str) -> bool:
        """Whether a user may play a game.

        The review service asks this: only buyers may write a review, including someone
        who received the game as a gift and someone who has since refunded it. So this
        answers "was it ever granted", and callers who need "still active" ask for the
        entitlement itself.
        """
        async with self._uow.read():
            ownership = await self._ownerships.find(game_id=game_id, owner_id=owner_id)
        return ownership is not None

    # --- internals -------------------------------------------------------

    async def _publish_granted(self, session, ownership: Ownership, *, causation_id: str) -> None:
        await self._publisher.enqueue(
            session,
            event_type=ev.OWNERSHIP_GRANTED,
            aggregate_type=ev.AGGREGATE_OWNERSHIP,
            aggregate_id=ownership.id,
            payload={
                "ownership_id": ownership.id,
                "order_id": ownership.order_id,
                "game_id": ownership.game_id,
                "owner_id": ownership.owner_id,
                "gifted_by": ownership.gifted_by,
                "granted_at": ownership.granted_at.isoformat() if ownership.granted_at else None,
            },
            causation_id=causation_id,
        )

    async def _publish_grant_failed(
        self,
        session,
        *,
        order_id: str,
        game_id: str,
        owner_id: str,
        reason: str,
        message: str,
        causation_id: str,
    ) -> None:
        logger.warning(
            "refusing to grant ownership",
            extra={
                "order_id": order_id,
                "game_id": game_id,
                "owner_id": owner_id,
                "reason": reason,
            },
        )
        await self._publisher.enqueue(
            session,
            event_type=ev.OWNERSHIP_GRANT_FAILED,
            aggregate_type=ev.AGGREGATE_OWNERSHIP,
            # Keyed by order so the failure lands on the same partition as everything
            # else about this purchase, and the saga sees it in order.
            aggregate_id=order_id,
            payload={
                "order_id": order_id,
                "game_id": game_id,
                "owner_id": owner_id,
                "reason": reason,
                "message": message,
            },
            causation_id=causation_id,
        )
