"""Withdrawal and promotions.

Requirement 1.9 asks for a discount applied by Support *with the developer's approval*, and
the requirement's two halves are what most of this file is about. Withdrawal is here too
because it is the other thing that changes whether a game can be bought.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.domain.game import Game, GameState
from app.domain.promotion import Promotion, PromotionState
from app.platform import errors
from app.platform.money import Money
from tests.fakes import FixedClock

CURRENCY = "IRR"
PRICE = Money(1_000_000, CURRENCY)


def published(clock: FixedClock) -> Game:
    game = Game.register(
        game_id="game-1",
        developer_id="dev-1",
        title="Neon Drift",
        description="A racing game.",
        now=clock.now(),
    )
    game.add_version(version_id="v-1", label="1.0.0", file_ref="m-1", size_bytes=1, now=clock.now())
    game.state = GameState.APPROVED
    game.suggest_price(PRICE, now=clock.now())
    game.accept_price(now=clock.now())
    game.publish(now=clock.now())
    return game


def proposal(clock: FixedClock, *, bps: int = 2000, offset_hours: int = 0, hours: int = 24):
    start = clock.now() + timedelta(hours=offset_hours)
    return Promotion.propose(
        promotion_id="promo-1",
        game_id="game-1",
        discount_bps=bps,
        starts_at=start,
        ends_at=start + timedelta(hours=hours),
        proposed_by="support-1",
        festival_id="festival-summer",
        now=clock.now(),
    )


# --- withdrawal ----------------------------------------------------------


def test_a_published_game_can_be_withdrawn():
    clock = FixedClock()
    game = published(clock)
    game.withdraw(reason="reported for stolen art", now=clock.now())

    assert game.state is GameState.WITHDRAWN
    assert game.withdrawn_at == clock.now()
    assert game.withdrawal_reason == "reported for stolen art"


def test_a_withdrawn_game_cannot_be_sold():
    clock = FixedClock()
    game = published(clock)
    game.withdraw(now=clock.now())

    with pytest.raises(errors.AppError) as caught:
        game.price_for_sale(clock.now())
    assert caught.value.reason == "GAME_WITHDRAWN"


def test_a_withdrawn_game_reports_a_different_reason_from_an_unpublished_one():
    """The two are not the same thing and a client shows different copy for each: "no longer
    on sale" against "not found"."""
    clock = FixedClock()
    withdrawn = published(clock)
    withdrawn.withdraw(now=clock.now())

    unpublished = published(clock)
    unpublished.state = GameState.APPROVED

    with pytest.raises(errors.AppError) as first:
        withdrawn.price_for_sale(clock.now())
    with pytest.raises(errors.AppError) as second:
        unpublished.price_for_sale(clock.now())

    assert first.value.reason == "GAME_WITHDRAWN"
    assert second.value.reason == "GAME_NOT_PUBLISHED"


def test_an_unpublished_game_cannot_be_withdrawn():
    clock = FixedClock()
    game = published(clock)
    game.state = GameState.APPROVED
    with pytest.raises(errors.AppError) as caught:
        game.withdraw(now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_a_withdrawn_game_can_be_relisted():
    clock = FixedClock()
    game = published(clock)
    game.withdraw(reason="temporary", now=clock.now())

    game.relist(now=clock.advance(days=1))

    assert game.state is GameState.PUBLISHED
    assert game.withdrawn_at is None
    assert game.withdrawal_reason == ""
    assert game.price_for_sale(clock.now()) == PRICE


def test_relisting_does_not_go_back_through_review():
    """The game was already approved and nothing about it changed by being off sale.

    A workflow that pretended the approval was undone would make every withdrawal a
    punishment for the developer rather than a control.
    """
    clock = FixedClock()
    game = published(clock)
    reviews_before = len(game.reviews)
    game.withdraw(now=clock.now())
    game.relist(now=clock.now())

    assert game.state is GameState.PUBLISHED
    assert len(game.reviews) == reviews_before


def test_a_published_game_cannot_be_relisted():
    clock = FixedClock()
    game = published(clock)
    with pytest.raises(errors.AppError) as caught:
        game.relist(now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_a_withdrawn_game_keeps_its_price():
    """People own it, and its store page is still linked from libraries and reviews."""
    clock = FixedClock()
    game = published(clock)
    game.withdraw(now=clock.now())
    assert game.final_price == PRICE


# --- proposing a promotion ----------------------------------------------


def test_a_proposed_promotion_changes_nothing_yet():
    """Requirement 1.9's approval step. Support proposing is not Support deciding."""
    clock = FixedClock()
    game = published(clock)
    game.add_promotion(proposal(clock))

    assert game.pending_promotion is not None
    assert game.live_promotion(clock.now()) is None
    assert game.price_for_sale(clock.now()) == PRICE


def test_a_discount_outside_the_allowed_range_is_refused():
    clock = FixedClock()
    for bps in (0, -100, 10_001):
        with pytest.raises(errors.AppError) as caught:
            proposal(clock, bps=bps)
        assert caught.value.reason == "PROMOTION_DISCOUNT_INVALID", bps


def test_making_a_game_free_is_allowed():
    """Requirement 1.9 permits it explicitly."""
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock, bps=10_000)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())

    assert game.price_for_sale(clock.now()).is_zero


def test_a_window_that_ends_before_it_starts_is_refused():
    clock = FixedClock()
    with pytest.raises(errors.AppError) as caught:
        Promotion.propose(
            promotion_id="p",
            game_id="g",
            discount_bps=1000,
            starts_at=clock.now() + timedelta(days=2),
            ends_at=clock.now() + timedelta(days=1),
            proposed_by="s",
            now=clock.now(),
        )
    assert caught.value.reason == "PROMOTION_WINDOW_INVALID"


def test_a_window_entirely_in_the_past_is_refused():
    """Accepting it would create something that looks like a promotion and does nothing."""
    clock = FixedClock()
    with pytest.raises(errors.AppError) as caught:
        Promotion.propose(
            promotion_id="p",
            game_id="g",
            discount_bps=1000,
            starts_at=clock.now() - timedelta(days=3),
            ends_at=clock.now() - timedelta(days=1),
            proposed_by="s",
            now=clock.now(),
        )
    assert caught.value.reason == "PROMOTION_WINDOW_INVALID"


def test_only_one_promotion_may_await_a_decision():
    """Two pending proposals would mean the developer approving one without knowing the other
    exists."""
    clock = FixedClock()
    game = published(clock)
    game.add_promotion(proposal(clock))

    second = proposal(clock, bps=3000)
    second.id = "promo-2"
    with pytest.raises(errors.AppError) as caught:
        game.add_promotion(second)
    assert caught.value.reason == "PROMOTION_ALREADY_PENDING"


# --- the developer's decision -------------------------------------------


def test_an_approved_promotion_discounts_the_price():
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock, bps=2000)
    game.add_promotion(promotion)

    promotion.approve(developer_id="dev-1", now=clock.now())

    assert game.price_for_sale(clock.now()) == Money(800_000, CURRENCY)
    assert game.live_promotion(clock.now()) is promotion


def test_a_rejected_promotion_leaves_the_price_alone():
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock)
    game.add_promotion(promotion)

    promotion.reject(developer_id="dev-1", note="too deep for a launch title", now=clock.now())

    assert game.price_for_sale(clock.now()) == PRICE
    assert promotion.state is PromotionState.REJECTED
    assert promotion.decision_note == "too deep for a launch title"


def test_a_promotion_cannot_be_decided_twice():
    clock = FixedClock()
    promotion = proposal(clock)
    promotion.approve(developer_id="dev-1", now=clock.now())

    with pytest.raises(errors.AppError) as caught:
        promotion.reject(developer_id="dev-1", now=clock.now())
    assert caught.value.reason == "PROMOTION_NOT_PENDING"


def test_a_decision_records_who_made_it():
    """An ACTIVE promotion with nobody accountable for approving it defeats the approval
    step. There is a CHECK constraint saying the same thing."""
    clock = FixedClock()
    promotion = proposal(clock)
    promotion.approve(developer_id="dev-7", now=clock.now())
    assert promotion.decided_by == "dev-7"
    assert promotion.decided_at == clock.now()


# --- the window ---------------------------------------------------------


def test_a_promotion_before_its_window_is_not_live():
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock, offset_hours=48)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())

    assert game.price_for_sale(clock.now()) == PRICE


def test_a_promotion_inside_its_window_is_live():
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock, offset_hours=48, bps=2500)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())

    clock.advance(hours=49)
    assert game.price_for_sale(clock.now()) == Money(750_000, CURRENCY)


def test_a_promotion_after_its_window_stops_applying():
    """The thing that makes a festival end. No job runs — the price is a function of time."""
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock, hours=24)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())

    assert game.price_for_sale(clock.now()) < PRICE
    clock.advance(hours=25)
    assert game.price_for_sale(clock.now()) == PRICE
    # Left ACTIVE rather than swept to a terminal state: "was active, window has passed" is
    # the honest record.
    assert promotion.state is PromotionState.ACTIVE


def test_the_window_is_half_open():
    """Live at the start, over at the end. An inclusive end would give one extra moment at
    the discounted price, and two systems disagreeing about that moment is a support ticket."""
    clock = FixedClock()
    promotion = proposal(clock, hours=10)
    promotion.approve(developer_id="dev-1", now=clock.now())

    assert promotion.is_live_at(promotion.starts_at) is True
    assert promotion.is_live_at(promotion.ends_at) is False


# --- overlapping promotions ---------------------------------------------


def test_the_largest_discount_wins_when_two_overlap():
    """Not the newest.

    A buyer shown 40% off should not pay 20% because somebody added a second promotion
    afterwards.
    """
    clock = FixedClock()
    game = published(clock)

    small = proposal(clock, bps=2000)
    game.add_promotion(small)
    small.approve(developer_id="dev-1", now=clock.now())

    large = proposal(clock, bps=4000)
    large.id = "promo-2"
    game.add_promotion(large)
    large.approve(developer_id="dev-1", now=clock.now())

    assert game.live_promotion(clock.now()).discount_bps == 4000
    assert game.price_for_sale(clock.now()) == Money(600_000, CURRENCY)


def test_a_cancelled_promotion_stops_applying_immediately():
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())
    assert game.price_for_sale(clock.now()) < PRICE

    assert promotion.cancel(cancelled_by="support-1", now=clock.now()) is True
    assert game.price_for_sale(clock.now()) == PRICE


def test_cancelling_twice_reports_that_nothing_changed():
    clock = FixedClock()
    promotion = proposal(clock)
    promotion.approve(developer_id="dev-1", now=clock.now())
    assert promotion.cancel(cancelled_by="s", now=clock.now()) is True
    assert promotion.cancel(cancelled_by="s", now=clock.now()) is False


def test_a_pending_promotion_can_be_cancelled():
    """Support withdrawing a proposal before the developer has looked at it."""
    clock = FixedClock()
    promotion = proposal(clock)
    assert promotion.cancel(cancelled_by="support-1", now=clock.now()) is True
    assert promotion.state is PromotionState.CANCELLED


# --- the arithmetic -----------------------------------------------------


def test_the_discount_is_rounded_not_the_result():
    """So a buyer is never charged a unit more than the percentage implies.

    2% of 1275 is 25.5, which rounds to 26 off — leaving 1249, not 1250.
    """
    clock = FixedClock()
    promotion = proposal(clock, bps=200)
    assert promotion.apply_to(Money(1_275, CURRENCY)) == Money(1_249, CURRENCY)


def test_a_full_discount_floors_at_zero_rather_than_going_negative():
    clock = FixedClock()
    promotion = proposal(clock, bps=10_000)
    assert promotion.apply_to(Money(999, CURRENCY)).is_zero


def test_a_tiny_price_can_survive_a_discount_unchanged():
    """1% of 10 rounds to 0 off. Correct: the currency has no unit smaller than one."""
    clock = FixedClock()
    promotion = proposal(clock, bps=100)
    assert promotion.apply_to(Money(10, CURRENCY)) == Money(10, CURRENCY)


def test_percent_off_is_for_display_only():
    clock = FixedClock()
    assert proposal(clock, bps=2550).percent_off == 25.5


# --- a withdrawn game with a live promotion -----------------------------


def test_withdrawal_beats_a_live_promotion():
    """A game off sale is off sale, discounted or not."""
    clock = FixedClock()
    game = published(clock)
    promotion = proposal(clock)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())
    game.withdraw(now=clock.now())

    with pytest.raises(errors.AppError) as caught:
        game.price_for_sale(clock.now())
    assert caught.value.reason == "GAME_WITHDRAWN"


# --- pre-orders ---------------------------------------------------------
#
# Requirement 1.5. The state exists because "on sale" and "playable" stop being the same
# thing: money is committed now, the entitlement is granted at release.


def priced(clock: FixedClock) -> Game:
    game = published(clock)
    game.state = GameState.PRICED
    game.published_at = None
    return game


def test_preorders_open_from_priced():
    clock = FixedClock()
    game = priced(clock)
    release = clock.now() + timedelta(days=30)

    game.open_preorders(release_at=release, now=clock.now())

    assert game.state is GameState.PREORDER
    assert game.release_at == release
    assert game.is_preorder is True


def test_a_preordered_game_is_purchasable():
    """The whole point: buyable before it exists."""
    clock = FixedClock()
    game = priced(clock)
    game.open_preorders(release_at=clock.now() + timedelta(days=30), now=clock.now())
    assert game.price_for_sale(clock.now()) == PRICE


def test_a_live_discount_applies_to_a_preorder():
    """A pre-order at a launch discount is what the buyer agreed to, and the price is fixed
    when they commit — so the discount has to be visible at that moment."""
    clock = FixedClock()
    game = priced(clock)
    game.open_preorders(release_at=clock.now() + timedelta(days=30), now=clock.now())
    promotion = proposal(clock, bps=1000)
    game.add_promotion(promotion)
    promotion.approve(developer_id="dev-1", now=clock.now())

    assert game.price_for_sale(clock.now()) == Money(900_000, CURRENCY)


def test_preorders_cannot_open_without_a_price():
    """A pre-order commits a specific amount. Holding funds against a price that might still
    change would be indefensible."""
    clock = FixedClock()
    game = published(clock)
    game.state = GameState.APPROVED
    game.final_price = None
    with pytest.raises(errors.AppError) as caught:
        game.open_preorders(release_at=clock.now() + timedelta(days=1), now=clock.now())
    assert caught.value.reason in ("GAME_WRONG_STATE", "FINAL_PRICE_NOT_SET")


def test_a_release_date_in_the_past_is_refused():
    """It would make every pre-order immediately capturable and defeat the state."""
    clock = FixedClock()
    game = priced(clock)
    with pytest.raises(errors.AppError) as caught:
        game.open_preorders(release_at=clock.now() - timedelta(days=1), now=clock.now())
    assert caught.value.reason == "RELEASE_DATE_IN_PAST"


def test_a_published_game_cannot_open_preorders():
    """A game already on sale has nothing to pre-order."""
    clock = FixedClock()
    game = published(clock)
    with pytest.raises(errors.AppError) as caught:
        game.open_preorders(release_at=clock.now() + timedelta(days=1), now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_releasing_makes_it_published():
    clock = FixedClock()
    game = priced(clock)
    game.open_preorders(release_at=clock.now() + timedelta(days=30), now=clock.now())

    at = clock.advance(days=30)
    game.release(now=at)

    assert game.state is GameState.PUBLISHED
    assert game.published_at == at


def test_only_a_preordered_game_can_be_released():
    clock = FixedClock()
    game = published(clock)
    with pytest.raises(errors.AppError) as caught:
        game.release(now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_a_preordered_game_can_be_withdrawn():
    """A cancelled release is exactly when withdrawal is needed most. The order service
    releases the holds when it sees the event."""
    clock = FixedClock()
    game = priced(clock)
    game.open_preorders(release_at=clock.now() + timedelta(days=30), now=clock.now())

    game.withdraw(reason="the release was cancelled", now=clock.now())

    assert game.state is GameState.WITHDRAWN
    with pytest.raises(errors.AppError) as caught:
        game.price_for_sale(clock.now())
    assert caught.value.reason == "GAME_WITHDRAWN"
