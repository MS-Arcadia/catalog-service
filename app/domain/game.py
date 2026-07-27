"""The Game aggregate and the publishing workflow.

This module is the whole point of the service. Everything else — HTTP, SQL, Kafka —
exists to get a request to these rules and a result back out. It imports nothing but
the platform's money and error types, so the rules can be read, and tested, without a
database anywhere in sight.

The state machine follows §6.4 of the architecture document with one correction from
the requirements: the requirements were finalised after the ambiguity document, and
they give the **developer** the final price and the act of publishing, where the older
diagram gave publishing to Support. Support proposes a price; it is only ever a
proposal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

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
    PUBLISHED = "PUBLISHED"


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
REASON_ALREADY_PUBLISHED = "GAME_ALREADY_PUBLISHED"
REASON_NOT_PUBLISHED = "GAME_NOT_PUBLISHED"
REASON_NEGATIVE_PRICE = "PRICE_NEGATIVE"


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
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None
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
        if not self.description.strip():
            raise errors.failed_precondition(
                "a description is required before submitting for review",
                reason="DESCRIPTION_REQUIRED",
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

        It changes no state and constrains nothing. The requirement is explicit that
        the developer sets the final price freely, so a suggestion that acted as a cap
        would be the wrong behaviour.
        """
        _require_non_negative(price)
        self._require_state(
            GameState.APPROVED, GameState.PRICED, GameState.PUBLISHED, action="suggest a price for"
        )
        self.suggested_price = price
        self.updated_at = now

    def set_final_price(self, price: Money, *, now: datetime) -> None:
        _require_non_negative(price)
        self._require_state(
            GameState.APPROVED, GameState.PRICED, GameState.PUBLISHED, action="price"
        )
        self.final_price = price
        # Pricing an already published game is a price change, not a step backwards.
        if self.state is GameState.APPROVED:
            self.state = GameState.PRICED
        self.updated_at = now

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

    def price_for_sale(self) -> Money:
        """The price a buyer pays, or a refusal if the game is not on sale.

        The order service asks this before starting a purchase saga, so "is it for
        sale" and "what does it cost" are answered by one rule that cannot disagree
        with itself.
        """
        if self.state is not GameState.PUBLISHED:
            raise errors.failed_precondition(
                f"game {self.id} is not published", reason=REASON_NOT_PUBLISHED
            )
        if self.final_price is None:
            raise errors.failed_precondition(
                f"game {self.id} has no price", reason=REASON_PRICE_NOT_SET
            )
        return self.final_price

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
