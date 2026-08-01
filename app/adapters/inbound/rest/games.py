"""Game endpoints: the catalogue anyone can browse, and the listing a developer owns.

Every route states who may call it in its ``dependencies``. That is deliberate: it makes
it impossible to add an endpoint without deciding on its authorisation, which is how
an unprotected write path gets shipped.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.encoders import jsonable_encoder

from app.adapters.inbound.rest.deps import (
    CacheDep,
    CallerDep,
    GameServiceDep,
    OwnershipServiceDep,
    PageDep,
)
from app.application.dto import (
    AddMediaRequest,
    AddVersionRequest,
    GameDetailView,
    GameView,
    Page,
    RegisterGameRequest,
    SaleabilityView,
    UpdateGameRequest,
)
from app.domain.game import GameState
from app.platform import errors
from app.platform.auth import Role, require

router = APIRouter(prefix="/v1/games", tags=["games"])

developer_only = Depends(require(Role.DEVELOPER))


# --- developer's own listings -------------------------------------------
#
# Declared before /{game_id} so that "mine" is not matched as a game id. FastAPI
# resolves routes in declaration order.


@router.get("/mine", response_model=Page[GameView], dependencies=[developer_only])
async def list_mine(
    service: GameServiceDep,
    caller: CallerDep,
    page: PageDep,
    state: Annotated[GameState | None, Query()] = None,
) -> Page[GameView]:
    return await service.list_mine(
        developer_id=caller.user_id, limit=page.limit, offset=page.offset, state=state
    )


# --- public catalogue ---------------------------------------------------


@router.get("", response_model=Page[GameView])
async def list_published(
    service: GameServiceDep,
    cache: CacheDep,
    page: PageDep,
    genre: Annotated[str, Query(max_length=50)] = "",
    q: Annotated[str, Query(max_length=200)] = "",
) -> Page[GameView]:
    """Browse published games. The only route with no authentication.

    A storefront that requires a login to look at is a storefront nobody finds.

    Cached: this is requirement 2.3's p95-under-300ms target, and the storefront
    is read hundreds of times for every write a developer makes. A stale listing
    for up to the cache's TTL is a fine trade — the price shown here is never
    what a purchase charges; order-service re-reads it synchronously before
    charging anyone.
    """
    key = f"games:list:{page.limit}:{page.offset}:{genre}:{q}"
    return await cache.get_or_set(
        key,
        lambda: _as_json(
            service.list_published(limit=page.limit, offset=page.offset, genre=genre, search=q)
        ),
    )


@router.get("/{game_id}", response_model=GameView)
async def get_public(service: GameServiceDep, cache: CacheDep, game_id: str) -> GameView:
    return await cache.get_or_set(f"games:{game_id}", lambda: _as_json(service.get_public(game_id)))


async def _as_json(awaitable: Awaitable[Any]) -> Any:
    """A cache stores JSON, not a Pydantic model — this is the one place that
    makes the two agree, so every route above stays free of the distinction."""
    return jsonable_encoder(await awaitable)


@router.get("/{game_id}/detail", response_model=GameDetailView)
async def get_detail(service: GameServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    """The game plus its review history, for its developer and for staff."""
    return await service.get_detail(
        game_id=game_id, requester_id=caller.user_id, is_staff=caller.is_staff
    )


# --- developer writes ---------------------------------------------------


@router.post(
    "",
    response_model=GameView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[developer_only],
)
async def register(
    service: GameServiceDep, caller: CallerDep, request: RegisterGameRequest
) -> GameView:
    return await service.register(developer_id=caller.user_id, request=request)


@router.patch("/{game_id}", response_model=GameView, dependencies=[developer_only])
async def update(
    service: GameServiceDep, caller: CallerDep, game_id: str, request: UpdateGameRequest
) -> GameView:
    return await service.update(game_id=game_id, developer_id=caller.user_id, request=request)


@router.post(
    "/{game_id}/versions",
    response_model=GameView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[developer_only],
)
async def add_version(
    service: GameServiceDep, caller: CallerDep, game_id: str, request: AddVersionRequest
) -> GameView:
    """Attach a build.

    Requirement 1.3: this does not send the game back for review. A published game
    stays on sale through its own patch.
    """
    return await service.add_version(game_id=game_id, developer_id=caller.user_id, request=request)


@router.delete(
    "/{game_id}/versions/{version_id}", response_model=GameView, dependencies=[developer_only]
)
async def remove_version(
    service: GameServiceDep, caller: CallerDep, game_id: str, version_id: str
) -> GameView:
    return await service.remove_version(
        game_id=game_id, developer_id=caller.user_id, version_id=version_id
    )


@router.post(
    "/{game_id}/media",
    response_model=GameView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[developer_only],
)
async def add_media(
    service: GameServiceDep, caller: CallerDep, game_id: str, request: AddMediaRequest
) -> GameView:
    """Attach a teaser or a screenshot by media id.

    The bytes live in the media service. Catalog stores a reference, which is what keeps
    a 4 GB build out of this database.
    """
    return await service.add_media(game_id=game_id, developer_id=caller.user_id, request=request)


@router.delete(
    "/{game_id}/media/{media_id}", response_model=GameView, dependencies=[developer_only]
)
async def remove_media(
    service: GameServiceDep, caller: CallerDep, game_id: str, media_id: str
) -> GameView:
    return await service.remove_media(
        game_id=game_id, developer_id=caller.user_id, media_id=media_id
    )


# --- questions other contexts ask --------------------------------------


@router.get("/{game_id}/saleability", response_model=SaleabilityView)
async def saleability(
    service: OwnershipServiceDep,
    caller: CallerDep,
    game_id: str,
    buyer_id: Annotated[str, Query(max_length=64)] = "",
) -> SaleabilityView:
    """Price, publication state and existing ownership, in one answer.

    The order service calls this before starting a purchase saga, and for a gift it has
    to ask about the *recipient*. Asking about someone else is therefore allowed, but
    only for staff or a service token — otherwise this is a "who owns what" lookup
    available to anyone with a login.

    A caller who is not allowed gets a refusal rather than an answer about themselves:
    quietly substituting a different subject would return data the client did not ask
    for and would act on as though it had.
    """
    subject = buyer_id or caller.user_id
    if subject != caller.user_id and not (caller.is_staff or "catalog:read" in caller.scopes):
        raise errors.permission_denied(
            "only staff and internal services may ask about another user's ownership",
            reason="FOREIGN_SUBJECT",
        )
    return await service.check_saleable(game_id=game_id, buyer_id=subject)
