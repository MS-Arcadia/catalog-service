"""Use cases a developer drives: register a game, edit it, attach builds and art.

Each one is a transaction. The pattern throughout is: load with a row lock, let the
aggregate decide, save, enqueue the event — all inside ``uow.begin()``, so the state
change and its announcement commit together or not at all.
"""

from __future__ import annotations

import logging

from app.application import events as ev
from app.application.dto import (
    AddMediaRequest,
    AddVersionRequest,
    GameDetailView,
    GameView,
    Page,
    RegisterGameRequest,
    UpdateGameRequest,
)
from app.application.ports import Clock, EventPublisher, GameRepository, IdFactory
from app.domain.game import Game, GameState
from app.platform import errors
from app.platform.db import UnitOfWork

logger = logging.getLogger(__name__)


class GameService:
    def __init__(
        self,
        *,
        uow: UnitOfWork,
        games: GameRepository,
        publisher: EventPublisher,
        clock: Clock,
        new_id: IdFactory,
    ) -> None:
        self._uow = uow
        self._games = games
        self._publisher = publisher
        self._clock = clock
        self._new_id = new_id

    # --- commands --------------------------------------------------------

    async def register(self, *, developer_id: str, request: RegisterGameRequest) -> GameView:
        game = Game.register(
            game_id=self._new_id(),
            developer_id=developer_id,
            title=request.title,
            description=request.description,
            min_requirements=request.min_requirements,
            genres=request.genres,
            tags=request.tags,
            now=self._clock.now(),
        )
        async with self._uow.begin() as session:
            await self._games.add(game)
            # No event for a DRAFT. Nobody outside this service can act on a game that
            # is not even submitted yet, and an event no consumer wants is noise on a
            # topic several services read.
            await session.flush()
        return GameView.of(game, now=self._clock.now())

    async def update(
        self, *, game_id: str, developer_id: str, request: UpdateGameRequest
    ) -> GameView:
        async with self._uow.begin() as session:
            game = await self._load_for_update(game_id)
            game.assert_developer(developer_id)
            game.update_details(
                title=request.title,
                description=request.description,
                min_requirements=request.min_requirements,
                genres=request.genres,
                tags=request.tags,
                now=self._clock.now(),
            )
            await self._games.save(game)
            # Only a published game's details are worth announcing: that is when Search
            # and the read-models actually hold a copy that has just gone stale.
            if game.state is GameState.PUBLISHED:
                await self._publisher.enqueue(
                    session,
                    event_type=ev.GAME_UPDATED,
                    aggregate_type=ev.AGGREGATE_GAME,
                    aggregate_id=game.id,
                    payload=_game_payload(game),
                )
        return GameView.of(game, now=self._clock.now())

    async def add_version(
        self, *, game_id: str, developer_id: str, request: AddVersionRequest
    ) -> GameView:
        async with self._uow.begin() as session:
            game = await self._load_for_update(game_id)
            game.assert_developer(developer_id)
            record = game.add_version(
                version_id=self._new_id(),
                label=request.version,
                file_ref=request.file_ref,
                size_bytes=request.size_bytes,
                notes=request.notes,
                now=self._clock.now(),
            )
            await self._games.save(game)
            await self._publisher.enqueue(
                session,
                event_type=ev.GAME_VERSION_ADDED,
                aggregate_type=ev.AGGREGATE_GAME,
                aggregate_id=game.id,
                payload={
                    "game_id": game.id,
                    "developer_id": game.developer_id,
                    "version_id": record.id,
                    "version": record.version,
                    "file_ref": record.file_ref,
                    "size_bytes": record.size_bytes,
                    "state": str(game.state),
                },
            )
        return GameView.of(game, now=self._clock.now())

    async def remove_version(self, *, game_id: str, developer_id: str, version_id: str) -> GameView:
        async with self._uow.begin():
            game = await self._load_for_update(game_id)
            game.assert_developer(developer_id)
            game.remove_version(version_id, now=self._clock.now())
            await self._games.save(game)
        return GameView.of(game, now=self._clock.now())

    async def add_media(
        self, *, game_id: str, developer_id: str, request: AddMediaRequest
    ) -> GameView:
        async with self._uow.begin():
            game = await self._load_for_update(game_id)
            game.assert_developer(developer_id)
            game.add_media(
                media_id=self._new_id(),
                kind=request.kind,
                media_ref=request.media_ref,
                now=self._clock.now(),
            )
            await self._games.save(game)
        return GameView.of(game, now=self._clock.now())

    async def remove_media(self, *, game_id: str, developer_id: str, media_id: str) -> GameView:
        async with self._uow.begin():
            game = await self._load_for_update(game_id)
            game.assert_developer(developer_id)
            game.remove_media(media_id, now=self._clock.now())
            await self._games.save(game)
        return GameView.of(game, now=self._clock.now())

    # --- queries ---------------------------------------------------------
    #
    # Reads open `uow.read()`, not `uow.begin()`. They need a session — the repositories take
    # it from `current_session` either way — but not a read-write transaction: one held open
    # across a slow query keeps a connection for no reason, and a query has nothing to commit.

    async def get_public(self, game_id: str) -> GameView:
        """A game as anyone may see it.

        An unpublished game is reported as not found rather than forbidden. "Forbidden"
        would confirm that a game with that id exists, which leaks a competitor's
        unannounced title.
        """
        async with self._uow.read():
            game = await self._games.get(game_id)
        if game is None:
            raise errors.not_found(f"game {game_id} was not found")
        # A withdrawn game is still shown. People own it, its store page is linked from
        # libraries and reviews, and 404ing it would break those for a game that genuinely
        # existed. It is simply not purchasable — `effective_price` and `state` say so.
        if game.state not in (GameState.PUBLISHED, GameState.WITHDRAWN):
            raise errors.not_found(f"game {game_id} was not found")
        return GameView.of(game, now=self._clock.now())

    async def get_detail(
        self, *, game_id: str, requester_id: str, is_staff: bool
    ) -> GameDetailView:
        async with self._uow.read():
            game = await self._games.get(game_id)
        if game is None:
            raise errors.not_found(f"game {game_id} was not found")
        if not is_staff and game.developer_id != requester_id:
            if game.state is not GameState.PUBLISHED:
                raise errors.not_found(f"game {game_id} was not found")
            raise errors.permission_denied(
                "only the developer and staff can see the review history",
                reason="NOT_GAME_DEVELOPER",
            )
        return GameDetailView.of(game, now=self._clock.now())

    async def list_published(
        self, *, limit: int, offset: int, genre: str = "", search: str = ""
    ) -> Page[GameView]:
        async with self._uow.read():
            games, total = await self._games.list_published(
                limit=limit, offset=offset, genre=genre, search=search
            )
        return Page(
            items=[GameView.of(g, now=self._clock.now()) for g in games],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def list_mine(
        self, *, developer_id: str, limit: int, offset: int, state: GameState | None = None
    ) -> Page[GameView]:
        async with self._uow.read():
            games, total = await self._games.list_for_developer(
                developer_id, limit=limit, offset=offset, state=state
            )
        return Page(
            items=[GameView.of(g, now=self._clock.now()) for g in games],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def list_review_queue(self, *, limit: int, offset: int) -> Page[GameView]:
        async with self._uow.read():
            games, total = await self._games.list_for_review(limit=limit, offset=offset)
        return Page(
            items=[GameView.of(g, now=self._clock.now()) for g in games],
            total=total,
            limit=limit,
            offset=offset,
        )

    # --- internals -------------------------------------------------------

    async def _load_for_update(self, game_id: str) -> Game:
        game = await self._games.get_for_update(game_id)
        if game is None:
            raise errors.not_found(f"game {game_id} was not found")
        return game


def _game_payload(game: Game) -> dict:
    """The shape every game event carries.

    Kept in one function so that Search, Festival and the profile read-model see a
    consistent game across all of them, rather than a slightly different subset per
    event type.
    """
    return {
        "game_id": game.id,
        "developer_id": game.developer_id,
        "title": game.title,
        "description": game.description,
        "state": str(game.state),
        "genres": list(game.genres),
        "tags": list(game.tags),
        "final_price": game.final_price.to_wire() if game.final_price else None,
        "teaser_ref": game.teaser_ref,
        "published_at": game.published_at.isoformat() if game.published_at else None,
    }
