"""The interfaces the use cases depend on.

This file is the dependency rule made concrete. The application layer imports these
protocols and nothing else from the outside; ``adapters/outbound`` implements them.
That inversion is what lets every use case be tested against in-memory fakes with no
database, no broker and no clock.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from app.domain.game import Game, GameState
from app.domain.ownership import Ownership


class Clock(Protocol):
    """Time, injected. A rule that reads the wall clock directly cannot be tested."""

    def now(self) -> datetime: ...


class IdFactory(Protocol):
    def __call__(self) -> str: ...


class GameRepository(Protocol):
    async def add(self, game: Game) -> None: ...

    async def get(self, game_id: str) -> Game | None: ...

    async def get_for_update(self, game_id: str) -> Game | None:
        """Load with a row lock, for a read-modify-write.

        Two Support reviewers acting at once, or a developer editing while Support
        approves, would otherwise interleave and lose one of the two changes.
        """
        ...

    async def save(self, game: Game) -> None: ...

    async def list_published(
        self,
        *,
        limit: int,
        offset: int,
        genre: str = "",
        search: str = "",
    ) -> tuple[list[Game], int]: ...

    async def list_for_developer(
        self, developer_id: str, *, limit: int, offset: int, state: GameState | None = None
    ) -> tuple[list[Game], int]: ...

    async def list_for_review(self, *, limit: int, offset: int) -> tuple[list[Game], int]: ...


class OwnershipRepository(Protocol):
    async def add(self, ownership: Ownership) -> None: ...

    async def find(self, *, game_id: str, owner_id: str) -> Ownership | None: ...

    async def find_for_update(self, *, game_id: str, owner_id: str) -> Ownership | None: ...

    async def find_by_order(self, order_id: str) -> Ownership | None:
        """Look up by order id, which is how the saga's grant stays idempotent."""
        ...

    async def save(self, ownership: Ownership) -> None: ...

    async def list_for_owner(
        self, owner_id: str, *, limit: int, offset: int, active_only: bool = True
    ) -> tuple[list[Ownership], int]: ...

    async def count_active_for_game(self, game_id: str) -> int: ...


class EventPublisher(Protocol):
    """Appends an event to the outbox inside the caller's transaction.

    Not "publishes": nothing here talks to Kafka. The name of the method is
    ``enqueue`` for exactly that reason — the send happens later, from the dispatcher,
    after the transaction that produced the event has committed.
    """

    async def enqueue(
        self,
        session: Any,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any],
        topic: str = "",
        causation_id: str = "",
    ) -> None: ...
