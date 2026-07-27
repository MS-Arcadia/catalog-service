"""In-memory implementations of every port.

These exist so that a use case can be tested with no database, no broker and no wall
clock. If a test needed any of those, the dependency rule would have been broken
somewhere and this file would be impossible to write — which makes it a check on the
architecture as well as a convenience.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from itertools import count

from app.domain.game import Game, GameState
from app.domain.ownership import Ownership, OwnershipStatus
from app.platform import errors


class FixedClock:
    """Time that only moves when a test moves it."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 7, 27, 12, 0, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs) -> datetime:
        self._now += timedelta(**kwargs)
        return self._now


def sequential_ids(prefix: str = "id"):
    counter = count(1)

    def make() -> str:
        return f"{prefix}-{next(counter)}"

    return make


class FakeUnitOfWork:
    """A transaction that does nothing.

    The in-memory repositories mutate dictionaries, so there is nothing to commit. What
    it does provide is the same nesting behaviour as the real one, so a use case that
    calls another behaves the same way under test.
    """

    def __init__(self) -> None:
        self.depth = 0
        self.commits = 0

    @asynccontextmanager
    async def begin(self):
        self.depth += 1
        try:
            yield None
        finally:
            self.depth -= 1
            if self.depth == 0:
                self.commits += 1


class FakeGameRepository:
    def __init__(self) -> None:
        self.games: dict[str, Game] = {}

    async def add(self, game: Game) -> None:
        if game.id in self.games:
            raise errors.already_exists(f"game {game.id} already exists")
        self.games[game.id] = game

    async def get(self, game_id: str) -> Game | None:
        return self.games.get(game_id)

    async def get_for_update(self, game_id: str) -> Game | None:
        return self.games.get(game_id)

    async def save(self, game: Game) -> None:
        if game.id not in self.games:
            raise errors.not_found(f"game {game.id} was not found")
        game.version += 1
        self.games[game.id] = game

    async def list_published(
        self, *, limit: int, offset: int, genre: str = "", search: str = ""
    ) -> tuple[list[Game], int]:
        items = [g for g in self.games.values() if g.state is GameState.PUBLISHED]
        if genre:
            items = [g for g in items if genre.lower() in g.genres]
        if search:
            items = [g for g in items if search.lower() in g.title.lower()]
        return items[offset : offset + limit], len(items)

    async def list_for_developer(
        self, developer_id: str, *, limit: int, offset: int, state: GameState | None = None
    ) -> tuple[list[Game], int]:
        items = [g for g in self.games.values() if g.developer_id == developer_id]
        if state is not None:
            items = [g for g in items if g.state is state]
        return items[offset : offset + limit], len(items)

    async def list_for_review(self, *, limit: int, offset: int) -> tuple[list[Game], int]:
        waiting = {GameState.SUBMITTED, GameState.IN_REVIEW, GameState.APPEALED}
        items = [g for g in self.games.values() if g.state in waiting]
        return items[offset : offset + limit], len(items)


class FakeOwnershipRepository:
    def __init__(self) -> None:
        self.items: dict[str, Ownership] = {}

    async def add(self, ownership: Ownership) -> None:
        # Mirrors the unique constraints the real table has, so a test that would have
        # violated one fails here too rather than only in production.
        for existing in self.items.values():
            if existing.game_id == ownership.game_id and existing.owner_id == ownership.owner_id:
                raise errors.already_exists("one entitlement per user per game")
            if existing.order_id == ownership.order_id:
                raise errors.already_exists("one entitlement per order")
        self.items[ownership.id] = ownership

    async def find(self, *, game_id: str, owner_id: str) -> Ownership | None:
        for item in self.items.values():
            if item.game_id == game_id and item.owner_id == owner_id:
                return item
        return None

    async def find_for_update(self, *, game_id: str, owner_id: str) -> Ownership | None:
        return await self.find(game_id=game_id, owner_id=owner_id)

    async def find_by_order(self, order_id: str) -> Ownership | None:
        for item in self.items.values():
            if item.order_id == order_id:
                return item
        return None

    async def save(self, ownership: Ownership) -> None:
        self.items[ownership.id] = ownership

    async def list_for_owner(
        self, owner_id: str, *, limit: int, offset: int, active_only: bool = True
    ) -> tuple[list[Ownership], int]:
        items = [o for o in self.items.values() if o.owner_id == owner_id]
        if active_only:
            items = [o for o in items if o.status is OwnershipStatus.ACTIVE]
        return items[offset : offset + limit], len(items)

    async def count_active_for_game(self, game_id: str) -> int:
        return sum(
            1
            for o in self.items.values()
            if o.game_id == game_id and o.status is OwnershipStatus.ACTIVE
        )


class RecordingPublisher:
    """Captures what would have been published.

    Tests assert on events as much as on state, because for a saga participant the event
    *is* the observable behaviour: a correct database row with no reply leaves the
    purchase stuck forever.
    """

    def __init__(self) -> None:
        self.events: list[dict] = []

    async def enqueue(
        self,
        session,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict,
        topic: str = "",
        causation_id: str = "",
    ) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "aggregate_type": aggregate_type,
                "aggregate_id": aggregate_id,
                "payload": payload,
                "topic": topic,
                "causation_id": causation_id,
            }
        )

    def types(self) -> list[str]:
        return [e["event_type"] for e in self.events]

    def last(self, event_type: str) -> dict:
        for event in reversed(self.events):
            if event["event_type"] == event_type:
                return event
        raise AssertionError(f"no {event_type} was published; got {self.types()}")

    def count(self, event_type: str) -> int:
        return sum(1 for e in self.events if e["event_type"] == event_type)
