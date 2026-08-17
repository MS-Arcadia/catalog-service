"""Ownership as a saga participant.

The order service cannot see exceptions — it is waiting for an event. So the assertions
here are as much about *which event was published* as about the stored state: a correct
database row with no reply leaves a purchase stuck forever, and a missing failure event
leaves a buyer charged for a game they never received.
"""

from __future__ import annotations

import pytest

from app.application import events as ev
from app.application.ownership_service import OwnershipService
from app.domain.game import Game, GameState
from app.domain.ownership import OwnershipStatus
from app.platform.money import Money
from tests.fakes import (
    FakeGameRepository,
    FakeOwnershipRepository,
    FakeUnitOfWork,
    FixedClock,
    RecordingPublisher,
    sequential_ids,
)

CURRENCY = "IRR"


class Harness:
    def __init__(self) -> None:
        self.clock = FixedClock()
        self.uow = FakeUnitOfWork()
        # The repositories are given the unit of work so they can refuse a call made outside a
        # scope, exactly as the real ones do.
        self.games = FakeGameRepository(self.uow)
        self.ownerships = FakeOwnershipRepository(self.uow)
        self.publisher = RecordingPublisher()
        self.service = OwnershipService(
            uow=self.uow,
            games=self.games,
            ownerships=self.ownerships,
            publisher=self.publisher,
            clock=self.clock,
            new_id=sequential_ids("own"),
        )

    async def with_published_game(self, game_id: str = "game-1") -> Game:
        game = Game.register(
            game_id=game_id,
            developer_id="dev-1",
            title="Neon Drift",
            description="A racing game.",
            now=self.clock.now(),
        )
        game.add_version(
            version_id="v-1", label="1.0.0", file_ref="m-1", size_bytes=1, now=self.clock.now()
        )
        game.state = GameState.APPROVED
        game.suggest_price(Money(1_000_000, CURRENCY), now=self.clock.now())
        game.accept_price(now=self.clock.now())
        game.publish(now=self.clock.now())
        async with self.uow.begin():
            await self.games.add(game)
        return game

    # --- scoped accessors for assertions ---------------------------------
    #
    # The repositories refuse a call made outside a unit of work, just as the real ones do, so
    # a test reading state back has to open one. These wrap that so the assertions stay
    # readable.

    async def save_game(self, game: Game) -> None:
        async with self.uow.begin():
            await self.games.save(game)

    async def ownership_of(self, *, game_id: str, owner_id: str):
        async with self.uow.read():
            return await self.ownerships.find(game_id=game_id, owner_id=owner_id)


@pytest.fixture
def harness() -> Harness:
    return Harness()


# --- the happy path ------------------------------------------------------


async def test_granting_ownership_publishes_the_reply_the_saga_waits_for(harness: Harness):
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    event = harness.publisher.last(ev.OWNERSHIP_GRANTED)
    assert event["payload"]["order_id"] == "order-1"
    assert event["payload"]["owner_id"] == "user-1"

    stored = await harness.ownership_of(game_id="game-1", owner_id="user-1")
    assert stored is not None
    assert stored.status is OwnershipStatus.ACTIVE


async def test_a_gift_records_who_sent_it(harness: Harness):
    """The recipient owns the game; the buyer is remembered as the sender."""
    await harness.with_published_game()
    await harness.service.grant(
        order_id="order-1", game_id="game-1", owner_id="recipient-1", gifted_by="buyer-1"
    )

    stored = await harness.ownership_of(game_id="game-1", owner_id="recipient-1")
    assert stored is not None
    assert stored.owner_id == "recipient-1"
    assert stored.gifted_by == "buyer-1"


# --- idempotency ---------------------------------------------------------


async def test_a_redelivered_grant_command_does_not_create_a_second_entitlement(
    harness: Harness,
):
    """Kafka delivers at least once, so this genuinely happens."""
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    assert len(harness.ownerships.items) == 1


async def test_a_redelivered_grant_command_replies_again_rather_than_going_quiet(
    harness: Harness,
):
    """The reason a command repeats is usually that the first reply was lost.

    Swallowing the duplicate would leave the saga waiting for a reply that never comes
    again — a purchase stuck forever. A second reply is harmless: the saga only advances
    from the step it is on.
    """
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    assert harness.publisher.count(ev.OWNERSHIP_GRANTED) == 2


# --- refusals arrive as events, never as exceptions ----------------------


async def test_owning_the_game_already_fails_the_grant_instead_of_raising(harness: Harness):
    """A business refusal must reach the saga as an event so it can refund the buyer.

    Raising would dead-letter the command and leave the buyer charged with nothing.
    """
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    await harness.service.grant(order_id="order-2", game_id="game-1", owner_id="user-1")

    event = harness.publisher.last(ev.OWNERSHIP_GRANT_FAILED)
    assert event["payload"]["reason"] == "GAME_ALREADY_OWNED"
    assert event["payload"]["order_id"] == "order-2"
    # Keyed by order, so the failure lands on the same partition as the rest of that
    # purchase and the saga sees it in order.
    assert event["aggregate_id"] == "order-2"


async def test_a_missing_game_fails_the_grant_rather_than_raising(harness: Harness):
    await harness.service.grant(order_id="order-1", game_id="nope", owner_id="user-1")
    assert harness.publisher.last(ev.OWNERSHIP_GRANT_FAILED)["payload"]["reason"] == (
        "GAME_NOT_FOUND"
    )


async def test_a_game_unpublished_after_purchase_fails_the_grant(harness: Harness):
    """The window between "priced and published" and "grant arrives" is real."""
    game = await harness.with_published_game()
    game.state = GameState.APPROVED
    await harness.save_game(game)

    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    assert harness.publisher.last(ev.OWNERSHIP_GRANT_FAILED)["payload"]["reason"] == (
        "GAME_NOT_PUBLISHED"
    )
    assert await harness.ownership_of(game_id="game-1", owner_id="user-1") is None


# --- revocation ----------------------------------------------------------


async def test_revoking_deactivates_the_entitlement_and_replies(harness: Harness):
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    await harness.service.revoke(order_id="order-1")

    stored = await harness.ownership_of(game_id="game-1", owner_id="user-1")
    assert stored is not None
    assert stored.status is OwnershipStatus.REVOKED
    assert harness.publisher.last(ev.OWNERSHIP_REVOKED)["payload"]["order_id"] == "order-1"


async def test_revoking_twice_is_not_an_error(harness: Harness):
    """The compensation path can run twice; the second run must be a no-op."""
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")
    await harness.service.revoke(order_id="order-1")
    await harness.service.revoke(order_id="order-1")

    assert harness.publisher.count(ev.OWNERSHIP_REVOKED) == 2


async def test_revoking_something_never_granted_still_replies(harness: Harness):
    """Compensation runs whether or not the grant got that far.

    Staying silent would hang the saga's rollback.
    """
    await harness.service.revoke(order_id="order-unknown")

    event = harness.publisher.last(ev.OWNERSHIP_REVOKED)
    assert event["payload"]["already_absent"] is True


async def test_a_refunded_game_can_be_bought_again(harness: Harness):
    """Re-granting reuses the row, so there is one history per (user, game)."""
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")
    await harness.service.revoke(order_id="order-1")

    await harness.service.grant(order_id="order-2", game_id="game-1", owner_id="user-1")

    stored = await harness.ownership_of(game_id="game-1", owner_id="user-1")
    assert stored is not None
    assert stored.status is OwnershipStatus.ACTIVE
    assert stored.order_id == "order-2"
    assert len(harness.ownerships.items) == 1


# --- the pre-flight question the order service asks ----------------------


async def test_saleability_reports_price_and_ownership_together(harness: Harness):
    await harness.with_published_game()
    view = await harness.service.check_saleable(game_id="game-1", buyer_id="user-1")

    assert view.purchasable is True
    assert view.already_owned is False
    assert view.price is not None
    assert view.price.amount_minor == "1000000"
    assert view.developer_id == "dev-1"


async def test_saleability_refuses_a_game_the_buyer_already_owns(harness: Harness):
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")

    view = await harness.service.check_saleable(game_id="game-1", buyer_id="user-1")
    assert view.purchasable is False
    assert view.already_owned is True
    assert view.reason == "GAME_ALREADY_OWNED"


async def test_saleability_refuses_an_unpublished_game(harness: Harness):
    game = await harness.with_published_game()
    game.state = GameState.DRAFT
    await harness.save_game(game)

    view = await harness.service.check_saleable(game_id="game-1", buyer_id="user-1")
    assert view.purchasable is False
    assert view.reason == "GAME_NOT_PUBLISHED"


async def test_a_user_who_refunded_still_counts_as_having_owned_the_game(harness: Harness):
    """Requirement 1.7: a refunder may still write a review, so "ever owned" is the
    question the review service needs answered."""
    await harness.with_published_game()
    await harness.service.grant(order_id="order-1", game_id="game-1", owner_id="user-1")
    await harness.service.revoke(order_id="order-1")

    assert await harness.service.owns(game_id="game-1", owner_id="user-1") is True
    view = await harness.service.check_saleable(game_id="game-1", buyer_id="user-1")
    assert view.already_owned is False
