"""Wiring for the HTTP layer.

The services themselves are built once at boot and hung on ``app.state``; these are the
accessors. Keeping them in one file means a router never reaches into the bootstrap
module, so the direction of dependency stays one-way.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query, Request

from app.application.game_service import GameService
from app.application.ownership_service import OwnershipService
from app.application.workflow_service import WorkflowService
from app.platform.auth import Principal, current_principal
from app.platform.cache import Cache


def games(request: Request) -> GameService:
    return request.app.state.game_service


def cache(request: Request) -> Cache:
    return request.app.state.cache


def workflow(request: Request) -> WorkflowService:
    return request.app.state.workflow_service


def ownerships(request: Request) -> OwnershipService:
    return request.app.state.ownership_service


class Pagination:
    """A bounded page.

    ``limit`` is capped rather than trusted. An unbounded page size is a denial of
    service one query string away — and the cap belongs at the edge, where the request
    arrives.
    """

    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ) -> None:
        self.limit = limit
        self.offset = offset


CacheDep = Annotated[Cache, Depends(cache)]
GameServiceDep = Annotated[GameService, Depends(games)]
WorkflowServiceDep = Annotated[WorkflowService, Depends(workflow)]
OwnershipServiceDep = Annotated[OwnershipService, Depends(ownerships)]
PageDep = Annotated[Pagination, Depends(Pagination)]
CallerDep = Annotated[Principal, Depends(current_principal)]
