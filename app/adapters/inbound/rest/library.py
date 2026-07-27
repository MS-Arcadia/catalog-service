"""Ownership endpoints: what a user owns, and the entitlement check other services make."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.adapters.inbound.rest.deps import CallerDep, OwnershipServiceDep, PageDep
from app.application.dto import OwnershipView, Page
from app.platform import errors

router = APIRouter(prefix="/v1", tags=["library"])


class EntitlementView(BaseModel):
    game_id: str
    user_id: str
    # Whether the game was ever granted. The review service needs this rather than
    # "currently owns": requirement 1.7 lets a user who has refunded still review.
    ever_owned: bool
    active: bool


@router.get("/library", response_model=Page[OwnershipView])
async def my_library(
    service: OwnershipServiceDep,
    caller: CallerDep,
    page: PageDep,
    include_revoked: Annotated[bool, Query()] = False,
) -> Page[OwnershipView]:
    return await service.library(
        owner_id=caller.user_id,
        limit=page.limit,
        offset=page.offset,
        active_only=not include_revoked,
    )


@router.get("/users/{user_id}/library", response_model=Page[OwnershipView])
async def user_library(
    service: OwnershipServiceDep,
    caller: CallerDep,
    user_id: str,
    page: PageDep,
) -> Page[OwnershipView]:
    """Another user's library.

    Only active entitlements, and only for staff or an internal service. The public
    version of this — with games the owner has chosen to hide — belongs to the profile
    service, which owns that preference.
    """
    if user_id != caller.user_id and not (caller.is_staff or "catalog:read" in caller.scopes):
        raise errors.permission_denied(
            "only staff and internal services may read another user's library",
            reason="FOREIGN_SUBJECT",
        )
    return await service.library(
        owner_id=user_id, limit=page.limit, offset=page.offset, active_only=True
    )


@router.get("/games/{game_id}/entitlement", response_model=EntitlementView)
async def entitlement(
    service: OwnershipServiceDep,
    caller: CallerDep,
    game_id: str,
    user_id: Annotated[str, Query(max_length=64)] = "",
) -> EntitlementView:
    """Whether a user is entitled to a game.

    The review service calls this to enforce "only buyers may review", including gift
    recipients and users who have since refunded — hence both flags.
    """
    subject = user_id or caller.user_id
    if subject != caller.user_id and not (caller.is_staff or "catalog:read" in caller.scopes):
        raise errors.permission_denied(
            "only staff and internal services may ask about another user's entitlement",
            reason="FOREIGN_SUBJECT",
        )
    saleability = await service.check_saleable(game_id=game_id, buyer_id=subject)
    ever = await service.owns(game_id=game_id, owner_id=subject)
    return EntitlementView(
        game_id=game_id,
        user_id=subject,
        ever_owned=ever,
        active=saleability.already_owned,
    )
