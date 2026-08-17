"""The Game aggregate and the publishing workflow.

This module is the whole point of the service. Everything else — HTTP, SQL, Kafka —
exists to get a request to these rules and a result back out. It imports nothing but
the platform's money and error types, so the rules can be read, and tested, without a
database anywhere in sight.

The state machine follows the publishing conversation, not a single button:

1. Support reviews the build, then **suggests a price**.
2. The developer **accepts** that suggestion or **rejects** it with a different price.
3. Staff **publish** — the game does not go on sale until that confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from app.domain.promotion import Promotion, PromotionState
from app.platform import errors
from app.platform.money import Money

TITLE_MAX = 200
DESCRIPTION_MAX = 10_000
REQUIREMENTS_MAX = 4_000
REVIEW_NOTE_MAX = 2_000


class GameState(StrEnum):
    """Where a game is in the publishing workflow."""

    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    IN_REVIEW = "IN_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    APPEALED = "APPEALED"
    PRICED = "PRICED"
    # Open for pre-order: buyable before release. Requirement 1.5 asks for this, and it needs
    # a state of its own because "on sale" and "playable" stop being the same thing — money is
    # committed now, the entitlement is granted at release.
    PREORDER = "PREORDER"
    PUBLISHED = "PUBLISHED"
    # Taken off sale after having been published. Existing owners keep their entitlement —
    # they paid for it — so this affects what can be *bought*, not what can be played.
    #
    # Not in the architecture document's state machine, which has no way to stop selling a
    # game at all. Support needs one for reported content, and a developer needs one to
    # retire a title.
    WITHDRAWN = "WITHDRAWN"


class MediaKind(StrEnum):
    TEASER = "TEASER"
    IMAGE = "IMAGE"


class ReviewDecision(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


# Reason codes. Stable, machine-readable, and referenced by tests and clients — the
# message text beside them can be reworded, these cannot.
REASON_WRONG_STATE = "GAME_WRONG_STATE"
REASON_NOT_OWNER = "NOT_GAME_DEVELOPER"
REASON_NO_VERSION = "GAME_HAS_NO_VERSION"
REASON_NOTE_REQUIRED = "REVIEW_NOTE_REQUIRED"
REASON_PRICE_NOT_SET = "FINAL_PRICE_NOT_SET"
REASON_NO_SUGGESTION = "PRICE_NOT_SUGGESTED"
REASON_ALREADY_PUBLISHED = "GAME_ALREADY_PUBLISHED"
REASON_NOT_PUBLISHED = "GAME_NOT_PUBLISHED"
REASON_NEGATIVE_PRICE = "PRICE_NEGATIVE"
REASON_WITHDRAWN = "GAME_WITHDRAWN"
REASON_RELEASE_IN_PAST = "RELEASE_DATE_IN_PAST"
REASON_NOT_PREORDER = "GAME_NOT_IN_PREORDER"
REASON_ALREADY_PENDING = "PROMOTION_ALREADY_PENDING"
REASON_NO_PROMOTION = "NO_PROMOTION"
REASON_LAST_VERSION = "LAST_VERSION_OF_PUBLISHED_GAME"


@dataclass(slots=True)
class GameVersion:
    """One uploaded build. ``file_ref`` is an id in the media service, never a path."""

    id: str
    version: str
    file_ref: str
    size_bytes: int
    uploaded_at: datetime
    notes: str = ""


@dataclass(slots=True)
class GameMedia:
    """A teaser or screenshot, again by reference to the media service."""

    id: str
    kind: MediaKind
    media_ref: str
    position: int = 0


@dataclass(slots=True)
class ReviewRecord:
    """One Support decision. Append-only: a re-review adds a record, never edits one.

    Keeping the history is what lets a developer's appeal be judged against what was
    actually said the first time.
    """

    id: str
    support_id: str
    decision: ReviewDecision
    note: str
    at: datetime
    appealed: bool = False
    appeal_note: str = ""


@dataclass(slots=True)
class Game:
    """A game and its progress towards being on sale."""

    id: str
    developer_id: str
    title: str
    description: str
    min_requirements: str
    state: GameState = GameState.DRAFT
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    suggested_price: Money | None = None
    final_price: Money | None = None
    versions: list[GameVersion] = field(default_factory=list)
    media: list[GameMedia] = field(default_factory=list)
    reviews: list[ReviewRecord] = field(default_factory=list)
    promotions: list[Promotion] = field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None
    withdrawn_at: datetime | None = None
    withdrawal_reason: str = ""
    # When a pre-ordered game becomes playable. Set on opening pre-orders, and the date shown
    # to a buyer committing money before there is anything to download.
    release_at: datetime | None = None
    version: int = 0

    # --- construction ----------------------------------------------------

    @classmethod
    def register(
        cls,
        *,
        game_id: str,
        developer_id: str,
        title: str,
        description: str,
        min_requirements: str = "",
        genres: list[str] | None = None,
        tags: list[str] | None = None,
        now: datetime,
    ) -> Game:
        return cls(
            id=game_id,
            developer_id=developer_id,
            title=_clean_title(title),
            description=_clean_text(description, DESCRIPTION_MAX, "description"),
            min_requirements=_clean_text(min_requirements, REQUIREMENTS_MAX, "min_requirements"),
            genres=_clean_labels(genres, "genres"),
            tags=_clean_labels(tags, "tags"),
            created_at=now,
            updated_at=now,
        )

    # --- guards ----------------------------------------------------------

    def assert_developer(self, developer_id: str) -> None:
        """Only the game's own developer may change it.

        Ownership of the *listing* is checked here in the domain rather than left to a
        role check at the edge, because DEVELOPER is a role many people hold and it
        must not let one of them edit another's game.
        """
        if self.developer_id != developer_id:
            raise errors.permission_denied(
                "this game belongs to another developer", reason=REASON_NOT_OWNER
            )

    def _require_state(self, *allowed: GameState, action: str) -> None:
        if self.state not in allowed:
            raise errors.failed_precondition(
                f"cannot {action} a game in state {self.state}; expected "
                f"{' or '.join(sorted(s.value for s in allowed))}",
                reason=REASON_WRONG_STATE,
                state=str(self.state),
            )

    @property
    def is_editable(self) -> bool:
        """A published game's specs stay editable; its workflow state does not.

        Requirement 1.3 is explicit that a developer updates details and builds
        without going back through review, so this is true in every state.
        """
        return True

    # --- developer edits -------------------------------------------------

    def update_details(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        min_requirements: str | None = None,
        genres: list[str] | None = None,
        tags: list[str] | None = None,
        now: datetime,
    ) -> None:
        if title is not None:
            self.title = _clean_title(title)
        if description is not None:
            self.description = _clean_text(description, DESCRIPTION_MAX, "description")
        if min_requirements is not None:
            self.min_requirements = _clean_text(
                min_requirements, REQUIREMENTS_MAX, "min_requirements"
            )
        if genres is not None:
            self.genres = _clean_labels(genres, "genres")
        if tags is not None:
            self.tags = _clean_labels(tags, "tags")
        self.updated_at = now

    def add_version(
        self,
        *,
        version_id: str,
        label: str,
        file_ref: str,
        size_bytes: int,
        notes: str = "",
        now: datetime,
    ) -> GameVersion:
        """Attach a build. Deliberately does not touch ``state``.

        Requirement 1.3: a developer updates or removes the file without a second
        Support approval. Sending a published game back to review on every patch would
        take it off sale for its own bugfix.
        """
        label = label.strip()
        if not label:
            raise errors.invalid_argument("a version label is required", reason="VERSION_REQUIRED")
        if any(v.version == label for v in self.versions):
            raise errors.already_exists(
                f"version {label!r} already exists for this game", reason="VERSION_EXISTS"
            )
        if not file_ref.strip():
            raise errors.invalid_argument(
                "a file reference is required", reason="FILE_REF_REQUIRED"
            )
        if size_bytes < 0:
            raise errors.invalid_argument("size_bytes cannot be negative", reason="SIZE_NEGATIVE")

        record = GameVersion(
            id=version_id,
            version=label,
            file_ref=file_ref.strip(),
            size_bytes=size_bytes,
            uploaded_at=now,
            notes=notes.strip(),
        )
        self.versions.append(record)
        self.updated_at = now
        return record

    def remove_version(self, version_id: str, *, now: datetime) -> GameVersion:
        for index, candidate in enumerate(self.versions):
            if candidate.id == version_id:
                # A published game must keep something to download. Removing the last
                # build of a game people have paid for would leave them owning nothing.
                if self.state is GameState.PUBLISHED and len(self.versions) == 1:
                    raise errors.failed_precondition(
                        "cannot remove the only version of a published game",
                        reason="LAST_VERSION_OF_PUBLISHED_GAME",
                    )
                self.updated_at = now
                return self.versions.pop(index)
        raise errors.not_found(f"version {version_id} does not exist on this game")

    def add_media(
        self, *, media_id: str, kind: MediaKind, media_ref: str, now: datetime
    ) -> GameMedia:
        if not media_ref.strip():
            raise errors.invalid_argument(
                "a media reference is required", reason="MEDIA_REF_REQUIRED"
            )
        if kind is MediaKind.TEASER and any(m.kind is MediaKind.TEASER for m in self.media):
            raise errors.already_exists(
                "this game already has a teaser; remove it first", reason="TEASER_EXISTS"
            )
        record = GameMedia(
            id=media_id,
            kind=kind,
            media_ref=media_ref.strip(),
            position=len(self.media),
        )
        self.media.append(record)
        self.updated_at = now
        return record

    def remove_media(self, media_id: str, *, now: datetime) -> GameMedia:
        for index, candidate in enumerate(self.media):
            if candidate.id == media_id:
                self.updated_at = now
                return self.media.pop(index)
        raise errors.not_found(f"media {media_id} does not exist on this game")

    # --- workflow --------------------------------------------------------

    def submit(self, *, now: datetime) -> None:
        """Send the game for Support review."""
        self._require_state(GameState.DRAFT, GameState.REJECTED, action="submit")
        if not self.versions:
            raise errors.failed_precondition(
                "upload at least one version before submitting for review",
                reason=REASON_NO_VERSION,
            )
        self.state = GameState.SUBMITTED
        self.updated_at = now

    def start_review(self, *, now: datetime) -> None:
        self._require_state(GameState.SUBMITTED, GameState.APPEALED, action="start reviewing")
        self.state = GameState.IN_REVIEW
        self.updated_at = now

    def approve(
        self, *, review_id: str, support_id: str, note: str = "", now: datetime
    ) -> ReviewRecord:
        self._require_state(GameState.IN_REVIEW, action="approve")
        record = ReviewRecord(
            id=review_id,
            support_id=support_id,
            decision=ReviewDecision.APPROVED,
            note=_clean_text(note, REVIEW_NOTE_MAX, "note"),
            at=now,
        )
        self.reviews.append(record)
        self.state = GameState.APPROVED
        self.updated_at = now
        return record

    def reject(self, *, review_id: str, support_id: str, note: str, now: datetime) -> ReviewRecord:
        """Reject with a mandatory explanation.

        The requirement says the note is compulsory on rejection, and it is enforced
        here rather than in the request schema: a developer told only "rejected" has
        nothing to fix, and cannot write a meaningful appeal.
        """
        self._require_state(GameState.IN_REVIEW, action="reject")
        cleaned = _clean_text(note, REVIEW_NOTE_MAX, "note")
        if not cleaned.strip():
            raise errors.invalid_argument(
                "a rejection must explain why", reason=REASON_NOTE_REQUIRED
            )
        record = ReviewRecord(
            id=review_id,
            support_id=support_id,
            decision=ReviewDecision.REJECTED,
            note=cleaned,
            at=now,
        )
        self.reviews.append(record)
        self.state = GameState.REJECTED
        self.updated_at = now
        return record

    def appeal(self, *, note: str, now: datetime) -> None:
        self._require_state(GameState.REJECTED, action="appeal")
        last = self.last_review
        if last is None:
            raise errors.failed_precondition(
                "there is no rejection to appeal", reason="NOTHING_TO_APPEAL"
            )
        if last.appealed:
            raise errors.conflict(
                "this rejection has already been appealed", reason="ALREADY_APPEALED"
            )
        last.appealed = True
        last.appeal_note = _clean_text(note, REVIEW_NOTE_MAX, "note")
        self.state = GameState.APPEALED
        self.updated_at = now

    def suggest_price(self, price: Money, *, now: datetime) -> None:
        """Record Support's proposed price.

        The developer cannot accept or counter until this exists. Suggesting while
        the game is still IN_REVIEW is allowed so the review screen can attach a
        price before Approve takes the card out of the queue.
        """
        _require_non_negative(price)
        self._require_state(
            GameState.IN_REVIEW,
            GameState.APPROVED,
            action="suggest a price for",
        )
        self.suggested_price = price
        self.updated_at = now

    def accept_price(self, *, now: datetime) -> None:
        """Take Support's suggestion as the sale price, and wait for staff to publish."""
        self._require_state(GameState.APPROVED, action="accept a price for")
        self._require_suggestion()
        self.final_price = self.suggested_price
        self.state = GameState.PRICED
        self.updated_at = now

    def reject_price(self, price: Money, *, now: datetime) -> None:
        """Refuse the suggestion and name the price the developer will sell at."""
        _require_non_negative(price)
        self._require_state(GameState.APPROVED, action="propose a different price for")
        self._require_suggestion()
        self.final_price = price
        self.state = GameState.PRICED
        self.updated_at = now

    def set_final_price(self, price: Money, *, now: datetime) -> None:
        """Change the price of a game that is already on sale.

        The first price is set by accept/reject, not here. Repricing a live listing
        is a price change, not a step backwards through the workflow.
        """
        _require_non_negative(price)
        self._require_state(GameState.PUBLISHED, GameState.PREORDER, action="reprice")
        self.final_price = price
        self.updated_at = now

    def _require_suggestion(self) -> None:
        if self.suggested_price is None:
            raise errors.failed_precondition(
                "support must suggest a price before the developer can answer it",
                reason=REASON_NO_SUGGESTION,
            )

    def publish(self, *, now: datetime) -> None:
        self._require_state(GameState.PRICED, action="publish")
        if self.final_price is None:
            raise errors.failed_precondition(
                "set a final price before publishing", reason=REASON_PRICE_NOT_SET
            )
        self.state = GameState.PUBLISHED
        self.published_at = now
        self.updated_at = now

    # --- queries used by other contexts ----------------------------------

    def open_preorders(self, *, release_at: datetime, now: datetime) -> None:
        """Let people buy the game before it is playable. Requirement 1.5.

        From PRICED, not from PUBLISHED: a game already on sale has nothing to pre-order. The
        price is required because a pre-order commits a specific amount of somebody's money —
        holding funds against a price that might change later would be indefensible.

        A release date in the past is refused. It would make every pre-order immediately
        capturable and defeat the point of the state.
        """
        self._require_state(GameState.PRICED, action="open pre-orders for")
        if self.final_price is None:
            raise errors.failed_precondition(
                "set a price before opening pre-orders", reason=REASON_PRICE_NOT_SET
            )
        if release_at <= now:
            raise errors.invalid_argument(
                "a release date must be in the future", reason=REASON_RELEASE_IN_PAST
            )
        self.state = GameState.PREORDER
        self.release_at = release_at
        self.updated_at = now

    def release(self, *, now: datetime) -> None:
        """Publish a pre-ordered game.

        The moment pre-orders become real purchases. The order service consumes `GamePublished`
        and captures the holds it placed, which is why this is a distinct transition rather
        than a developer calling `publish` again.
        """
        self._require_state(GameState.PREORDER, action="release")
        if self.final_price is None:
            raise errors.failed_precondition(
                "set a price before releasing", reason=REASON_PRICE_NOT_SET
            )
        self.state = GameState.PUBLISHED
        self.published_at = now
        self.updated_at = now

    @property
    def is_preorder(self) -> bool:
        return self.state is GameState.PREORDER

    def withdraw(self, *, reason: str = "", now: datetime) -> None:
        """Take a published game off sale.

        Existing owners keep their entitlement — they paid for it, and revoking on withdrawal
        would punish them for somebody else's decision. This stops it being *bought*.

        Available to the developer, who may be retiring a title, and to staff, who may be
        acting on a report. The domain does not distinguish: the caller has already been
        authorised, and the reason is recorded either way.
        """
        # A pre-ordered game can be withdrawn too — a cancelled release is exactly when it is
        # needed most, and the order service releases the holds when it sees the event.
        self._require_state(GameState.PUBLISHED, GameState.PREORDER, action="withdraw")
        self.state = GameState.WITHDRAWN
        self.withdrawal_reason = _clean_text(reason, REVIEW_NOTE_MAX, "reason")
        self.withdrawn_at = now
        self.updated_at = now

    def relist(self, *, now: datetime) -> None:
        """Put a withdrawn game back on sale.

        Straight back to PUBLISHED rather than through review again: the game was already
        approved, and nothing about it changed by being off sale. If the withdrawal was for
        content Support objected to, the fix is a new build and Support withdrawing it again —
        not a workflow that pretends the approval was undone.
        """
        self._require_state(GameState.WITHDRAWN, action="relist")
        if self.final_price is None:
            raise errors.failed_precondition(
                "set a price before relisting", reason=REASON_PRICE_NOT_SET
            )
        self.state = GameState.PUBLISHED
        self.withdrawal_reason = ""
        self.withdrawn_at = None
        self.updated_at = now

    # --- promotions -------------------------------------------------------

    def live_promotion(self, now: datetime) -> Promotion | None:
        """The promotion affecting the price at ``now``, if any.

        If several overlap — a festival and a publisher's own sale, say — the **largest
        discount** wins. Not the newest: a buyer who was shown 40% off should not pay 20%
        because somebody added a second promotion afterwards.
        """
        live = [p for p in self.promotions if p.is_live_at(now)]
        if not live:
            return None
        return max(live, key=lambda p: p.discount_bps)

    def add_promotion(self, promotion: Promotion) -> None:
        """Attach a proposed promotion.

        Only one may be awaiting a decision at a time. Two pending proposals would leave the
        developer approving one without knowing the other exists.
        """
        if any(p.state is PromotionState.PENDING for p in self.promotions):
            raise errors.conflict(
                "this game already has a promotion awaiting the developer's decision",
                reason=REASON_ALREADY_PENDING,
            )
        self.promotions.append(promotion)

    def promotion(self, promotion_id: str) -> Promotion:
        for candidate in self.promotions:
            if candidate.id == promotion_id:
                return candidate
        raise errors.not_found(
            f"promotion {promotion_id} does not exist on this game", reason=REASON_NO_PROMOTION
        )

    @property
    def pending_promotion(self) -> Promotion | None:
        for candidate in self.promotions:
            if candidate.state is PromotionState.PENDING:
                return candidate
        return None

    # --- what a buyer pays ------------------------------------------------

    def price_for_sale(self, now: datetime) -> Money:
        """The price a buyer pays, or a refusal if the game is not on sale.

        The order service asks this before starting a purchase saga, so "is it for sale", "what
        does it cost" and "is it discounted right now" are answered by one rule that cannot
        disagree with itself. A separate discount lookup would eventually be done at a
        different moment and sell at a price nobody offered.

        Takes ``now`` because a promotion has a window. The price is a function of time, and
        pretending otherwise is how a discount outlives its festival.
        """
        if self.state is GameState.WITHDRAWN:
            raise errors.failed_precondition(
                f"game {self.id} is no longer on sale", reason=REASON_WITHDRAWN
            )
        # PREORDER counts as on sale. It is the whole point of the state: money is committed
        # now, and a discount that is live now applies to it — a pre-order at a launch price is
        # what a buyer agreed to.
        if self.state not in (GameState.PUBLISHED, GameState.PREORDER):
            raise errors.failed_precondition(
                f"game {self.id} is not published", reason=REASON_NOT_PUBLISHED
            )
        if self.final_price is None:
            raise errors.failed_precondition(
                f"game {self.id} has no price", reason=REASON_PRICE_NOT_SET
            )

        promotion = self.live_promotion(now)
        if promotion is None:
            return self.final_price
        return promotion.apply_to(self.final_price)

    @property
    def last_review(self) -> ReviewRecord | None:
        return self.reviews[-1] if self.reviews else None

    @property
    def teaser_ref(self) -> str:
        for item in self.media:
            if item.kind is MediaKind.TEASER:
                return item.media_ref
        return ""

    @property
    def latest_version(self) -> GameVersion | None:
        if not self.versions:
            return None
        return max(self.versions, key=lambda v: v.uploaded_at)


# --- validation helpers --------------------------------------------------


def _clean_title(title: str) -> str:
    cleaned = " ".join(title.split())
    if not cleaned:
        raise errors.invalid_argument("a title is required", reason="TITLE_REQUIRED")
    if len(cleaned) > TITLE_MAX:
        raise errors.invalid_argument(
            f"the title must be at most {TITLE_MAX} characters", reason="TITLE_TOO_LONG"
        )
    return cleaned


def _clean_text(value: str, limit: int, field_name: str) -> str:
    cleaned = (value or "").strip()
    if len(cleaned) > limit:
        raise errors.invalid_argument(
            f"{field_name} must be at most {limit} characters",
            reason=f"{field_name.upper()}_TOO_LONG",
        )
    return cleaned


def _clean_labels(values: list[str] | None, field_name: str) -> list[str]:
    if not values:
        return []
    cleaned: list[str] = []
    for raw in values:
        label = " ".join(str(raw).split()).lower()
        if not label:
            continue
        if len(label) > 50:
            raise errors.invalid_argument(
                f"each {field_name} entry must be at most 50 characters",
                reason=f"{field_name.upper()}_TOO_LONG",
            )
        if label not in cleaned:
            cleaned.append(label)
    if len(cleaned) > 20:
        raise errors.invalid_argument(
            f"at most 20 {field_name} entries are allowed", reason=f"TOO_MANY_{field_name.upper()}"
        )
    return cleaned


def _require_non_negative(price: Money) -> None:
    # Zero is allowed on purpose: a festival can make a game free, and so can a
    # developer.
    if price.is_negative:
        raise errors.invalid_argument("a price cannot be negative", reason=REASON_NEGATIVE_PRICE)
