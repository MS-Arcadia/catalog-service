"""The publishing workflow, tested as a state machine.

These are the rules a reviewer of this repository should read first, so the test names
are sentences rather than method names.
"""

from __future__ import annotations

import pytest

from app.domain.game import Game, GameState, MediaKind
from app.platform import errors
from app.platform.money import Money
from tests.fakes import FixedClock

CURRENCY = "IRR"


def a_game(clock: FixedClock, *, with_version: bool = True) -> Game:
    game = Game.register(
        game_id="game-1",
        developer_id="dev-1",
        title="  Neon   Drift  ",
        description="A racing game.",
        min_requirements="4 GB RAM",
        genres=["Racing", "racing", "Indie"],
        tags=["fast"],
        now=clock.now(),
    )
    if with_version:
        game.add_version(
            version_id="v-1",
            label="1.0.0",
            file_ref="media-1",
            size_bytes=1024,
            now=clock.now(),
        )
    return game


def approved(clock: FixedClock) -> Game:
    game = a_game(clock)
    game.submit(now=clock.now())
    game.start_review(now=clock.now())
    game.approve(review_id="r-1", support_id="sup-1", now=clock.now())
    return game


def priced(clock: FixedClock, *, final: Money | None = None) -> Game:
    """Approved, with a suggestion answered, waiting for staff to publish."""
    game = approved(clock)
    suggested = Money(500_000, CURRENCY)
    game.suggest_price(suggested, now=clock.now())
    if final is None or final == suggested:
        game.accept_price(now=clock.now())
    else:
        game.reject_price(final, now=clock.now())
    return game


# --- registration --------------------------------------------------------


def test_a_registered_game_starts_as_a_draft():
    clock = FixedClock()
    game = a_game(clock)
    assert game.state is GameState.DRAFT


def test_registration_normalises_whitespace_and_deduplicates_genres():
    clock = FixedClock()
    game = a_game(clock)
    assert game.title == "Neon Drift"
    # Case-folded and de-duplicated, so "Racing" and "racing" are one genre and a
    # filter for either finds the game.
    assert game.genres == ["racing", "indie"]


def test_a_game_cannot_be_registered_without_a_title():
    clock = FixedClock()
    with pytest.raises(errors.AppError) as caught:
        Game.register(
            game_id="g",
            developer_id="dev-1",
            title="   ",
            description="x",
            now=clock.now(),
        )
    assert caught.value.reason == "TITLE_REQUIRED"


# --- submission ----------------------------------------------------------


def test_a_game_with_no_build_cannot_be_submitted_for_review():
    """Support has to review something. An empty submission wastes a reviewer's turn."""
    clock = FixedClock()
    game = a_game(clock, with_version=False)
    with pytest.raises(errors.AppError) as caught:
        game.submit(now=clock.now())
    assert caught.value.reason == "GAME_HAS_NO_VERSION"
    assert game.state is GameState.DRAFT


def test_a_game_with_no_description_can_still_be_submitted():
    """The developer UI does not collect a description on the submit step.

    An empty blurb is a worse storefront than a blocked review queue, so submit
    only insists on a build.
    """
    clock = FixedClock()
    game = a_game(clock)
    game.update_details(description="", now=clock.now())
    game.submit(now=clock.now())
    assert game.state is GameState.SUBMITTED


def test_a_submitted_game_cannot_be_submitted_again():
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    with pytest.raises(errors.AppError) as caught:
        game.submit(now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


# --- review --------------------------------------------------------------


def test_a_rejection_must_explain_itself():
    """The mandatory note from requirement 1.3.

    Without it the developer has nothing to fix and cannot write a real appeal.
    """
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    game.start_review(now=clock.now())
    with pytest.raises(errors.AppError) as caught:
        game.reject(review_id="r-1", support_id="sup-1", note="   ", now=clock.now())
    assert caught.value.reason == "REVIEW_NOTE_REQUIRED"
    # The rejection did not take effect, so the game is still under review rather than
    # stuck in a state nobody explained.
    assert game.state is GameState.IN_REVIEW


def test_an_approval_does_not_need_a_note():
    clock = FixedClock()
    game = approved(clock)
    assert game.state is GameState.APPROVED
    assert game.last_review is not None
    assert game.last_review.note == ""


def test_a_game_cannot_be_approved_before_review_starts():
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    with pytest.raises(errors.AppError) as caught:
        game.approve(review_id="r-1", support_id="sup-1", now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_the_review_history_is_kept_rather_than_overwritten():
    """A re-review appends. The first decision is what an appeal is judged against."""
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    game.start_review(now=clock.now())
    game.reject(review_id="r-1", support_id="sup-1", note="crashes on launch", now=clock.now())
    game.appeal(note="fixed in 1.0.1", now=clock.now())
    game.start_review(now=clock.now())
    game.approve(review_id="r-2", support_id="sup-2", note="looks good now", now=clock.now())

    assert len(game.reviews) == 2
    assert game.reviews[0].note == "crashes on launch"
    assert game.reviews[0].appealed is True
    assert game.reviews[0].appeal_note == "fixed in 1.0.1"


# --- appeal --------------------------------------------------------------


def test_only_a_rejected_game_can_be_appealed():
    clock = FixedClock()
    game = approved(clock)
    with pytest.raises(errors.AppError) as caught:
        game.appeal(note="please reconsider", now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_the_same_rejection_cannot_be_appealed_twice():
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    game.start_review(now=clock.now())
    game.reject(review_id="r-1", support_id="sup-1", note="no", now=clock.now())
    game.appeal(note="first appeal", now=clock.now())
    game.state = GameState.REJECTED  # as if a second reviewer rejected it again
    with pytest.raises(errors.AppError) as caught:
        game.appeal(note="second appeal", now=clock.now())
    assert caught.value.reason == "ALREADY_APPEALED"


# --- pricing -------------------------------------------------------------


def test_accepting_the_suggestion_uses_it_as_the_sale_price():
    clock = FixedClock()
    game = approved(clock)
    game.suggest_price(Money(500_000, CURRENCY), now=clock.now())
    game.accept_price(now=clock.now())

    assert game.final_price == Money(500_000, CURRENCY)
    assert game.state is GameState.PRICED


def test_rejecting_the_suggestion_sets_the_developers_price():
    clock = FixedClock()
    game = approved(clock)
    game.suggest_price(Money(500_000, CURRENCY), now=clock.now())
    game.reject_price(Money(2_000_000, CURRENCY), now=clock.now())

    assert game.suggested_price == Money(500_000, CURRENCY)
    assert game.final_price == Money(2_000_000, CURRENCY)
    assert game.state is GameState.PRICED


def test_the_developer_cannot_answer_a_price_before_one_is_suggested():
    clock = FixedClock()
    game = approved(clock)
    with pytest.raises(errors.AppError) as caught:
        game.accept_price(now=clock.now())
    assert caught.value.reason == "PRICE_NOT_SUGGESTED"


def test_support_can_suggest_a_price_while_the_game_is_still_in_review():
    """The review screen offers a price before Approve, not after the card leaves the queue."""
    clock = FixedClock()
    game = a_game(clock)
    game.submit(now=clock.now())
    game.start_review(now=clock.now())
    game.suggest_price(Money(500_000, CURRENCY), now=clock.now())
    assert game.suggested_price == Money(500_000, CURRENCY)
    assert game.state is GameState.IN_REVIEW


def test_a_game_can_be_free():
    """A price of zero is legitimate — a festival, or a developer's choice."""
    clock = FixedClock()
    game = approved(clock)
    game.suggest_price(Money(0, CURRENCY), now=clock.now())
    game.accept_price(now=clock.now())
    assert game.final_price == Money(0, CURRENCY)


def test_a_price_cannot_be_negative():
    clock = FixedClock()
    game = approved(clock)
    game.suggest_price(Money(500_000, CURRENCY), now=clock.now())
    with pytest.raises(errors.AppError) as caught:
        game.reject_price(Money(-1, CURRENCY), now=clock.now())
    assert caught.value.reason == "PRICE_NEGATIVE"


def test_an_unapproved_game_cannot_be_priced():
    clock = FixedClock()
    game = a_game(clock)
    with pytest.raises(errors.AppError) as caught:
        game.reject_price(Money(1_000, CURRENCY), now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_repricing_a_published_game_keeps_it_published():
    """A price change is not a step backwards through the workflow."""
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    game.publish(now=clock.now())
    game.set_final_price(Money(800, CURRENCY), now=clock.now())

    assert game.state is GameState.PUBLISHED
    assert game.final_price == Money(800, CURRENCY)


# --- publication ---------------------------------------------------------


def test_a_game_cannot_be_published_before_it_is_priced():
    clock = FixedClock()
    game = approved(clock)
    with pytest.raises(errors.AppError) as caught:
        game.publish(now=clock.now())
    assert caught.value.reason == "GAME_WRONG_STATE"


def test_publishing_records_when_it_happened():
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    at = clock.advance(hours=2)
    game.publish(now=at)

    assert game.state is GameState.PUBLISHED
    assert game.published_at == at


def test_an_unpublished_game_has_no_sale_price():
    """What the order service asks. One rule answers all of "is it for sale", "what does it
    cost" and "is it discounted right now" — which is why it takes a moment in time."""
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    with pytest.raises(errors.AppError) as caught:
        game.price_for_sale(clock.now())
    assert caught.value.reason == "GAME_NOT_PUBLISHED"


def test_a_published_game_reports_its_price():
    clock = FixedClock()
    game = priced(clock, final=Money(1_500, CURRENCY))
    game.publish(now=clock.now())
    assert game.price_for_sale(clock.now()) == Money(1_500, CURRENCY)


# --- developer edits after publication -----------------------------------


def test_a_published_game_accepts_a_new_build_without_going_back_to_review():
    """Requirement 1.3, and the reason it matters: a game must not leave the store to
    ship its own bugfix."""
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    game.publish(now=clock.now())

    game.add_version(
        version_id="v-2", label="1.0.1", file_ref="media-2", size_bytes=2048, now=clock.now()
    )

    assert game.state is GameState.PUBLISHED
    assert len(game.versions) == 2


def test_the_last_build_of_a_published_game_cannot_be_removed():
    """People have paid for it. Removing the only build leaves them owning nothing."""
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    game.publish(now=clock.now())

    with pytest.raises(errors.AppError) as caught:
        game.remove_version("v-1", now=clock.now())
    assert caught.value.reason == "LAST_VERSION_OF_PUBLISHED_GAME"


def test_an_older_build_of_a_published_game_can_be_removed():
    clock = FixedClock()
    game = priced(clock, final=Money(1_000, CURRENCY))
    game.publish(now=clock.now())
    game.add_version(
        version_id="v-2", label="1.0.1", file_ref="media-2", size_bytes=2048, now=clock.now()
    )

    game.remove_version("v-1", now=clock.now())
    assert [v.version for v in game.versions] == ["1.0.1"]


def test_a_duplicate_version_label_is_rejected():
    clock = FixedClock()
    game = a_game(clock)
    with pytest.raises(errors.AppError) as caught:
        game.add_version(
            version_id="v-2", label="1.0.0", file_ref="media-2", size_bytes=1, now=clock.now()
        )
    assert caught.value.reason == "VERSION_EXISTS"


def test_a_game_has_at_most_one_teaser():
    clock = FixedClock()
    game = a_game(clock)
    game.add_media(media_id="m-1", kind=MediaKind.TEASER, media_ref="media-9", now=clock.now())
    with pytest.raises(errors.AppError) as caught:
        game.add_media(media_id="m-2", kind=MediaKind.TEASER, media_ref="media-10", now=clock.now())
    assert caught.value.reason == "TEASER_EXISTS"


def test_screenshots_are_not_limited_to_one():
    clock = FixedClock()
    game = a_game(clock)
    game.add_media(media_id="m-1", kind=MediaKind.IMAGE, media_ref="a", now=clock.now())
    game.add_media(media_id="m-2", kind=MediaKind.IMAGE, media_ref="b", now=clock.now())
    assert len(game.media) == 2


# --- authorisation inside the domain -------------------------------------


def test_another_developer_cannot_touch_someone_elses_game():
    """DEVELOPER is a role many people hold, so the role check at the edge is not enough."""
    clock = FixedClock()
    game = a_game(clock)
    with pytest.raises(errors.AppError) as caught:
        game.assert_developer("dev-2")
    assert caught.value.reason == "NOT_GAME_DEVELOPER"
    assert caught.value.http_status == 403
