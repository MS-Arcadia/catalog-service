"""Publishing workflow endpoints.

The routes divide cleanly by who drives each step, and that division is the
requirement: Support judges, the developer decides the price and pushes the button.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.adapters.inbound.rest.deps import (
    CallerDep,
    GameServiceDep,
    PageDep,
    WorkflowServiceDep,
)
from app.application.dto import (
    AppealRequest,
    GameDetailView,
    GameView,
    Page,
    PriceRequest,
    ReviewRequest,
)
from app.platform.auth import Role, require

router = APIRouter(prefix="/v1", tags=["workflow"])

developer_only = Depends(require(Role.DEVELOPER))
staff_only = Depends(require(Role.SUPPORT, Role.ADMIN))


# --- the developer's side -----------------------------------------------


@router.post(
    "/games/{game_id}/submit", response_model=GameDetailView, dependencies=[developer_only]
)
async def submit(service: WorkflowServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    return await service.submit(game_id=game_id, developer_id=caller.user_id)


@router.post(
    "/games/{game_id}/appeal", response_model=GameDetailView, dependencies=[developer_only]
)
async def appeal(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: AppealRequest
) -> GameDetailView:
    """Contest a rejection.

    The note is required. An appeal that says nothing gives the reviewer nothing new to
    weigh, and would just cycle the game through the queue again.
    """
    return await service.appeal(game_id=game_id, developer_id=caller.user_id, request=request)


@router.post("/games/{game_id}/price", response_model=GameDetailView, dependencies=[developer_only])
async def set_final_price(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: PriceRequest
) -> GameDetailView:
    """Set the price the game sells at.

    Support's suggestion, if there is one, does not constrain this. Requirement 1.3
    gives the developer the final say.
    """
    return await service.set_final_price(
        game_id=game_id, developer_id=caller.user_id, request=request
    )


@router.post(
    "/games/{game_id}/publish", response_model=GameDetailView, dependencies=[developer_only]
)
async def publish(service: WorkflowServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    """Put the game on sale.

    The developer publishes, not Support. §6.4's diagram gives this to Support, but the
    requirements were finalised afterwards and give it to the developer along with the
    final price; the requirements win.
    """
    return await service.publish(game_id=game_id, developer_id=caller.user_id)


# --- Support's side -----------------------------------------------------


@router.get("/review-queue", response_model=Page[GameView], dependencies=[staff_only])
async def review_queue(service: GameServiceDep, page: PageDep) -> Page[GameView]:
    """Everything waiting on a reviewer, oldest first."""
    return await service.list_review_queue(limit=page.limit, offset=page.offset)


@router.post(
    "/games/{game_id}/review/start", response_model=GameDetailView, dependencies=[staff_only]
)
async def start_review(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str
) -> GameDetailView:
    """Claim a submission, so two reviewers do not work the same title."""
    return await service.start_review(game_id=game_id, support_id=caller.user_id)


@router.post(
    "/games/{game_id}/review/approve", response_model=GameDetailView, dependencies=[staff_only]
)
async def approve(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: ReviewRequest
) -> GameDetailView:
    return await service.approve(game_id=game_id, support_id=caller.user_id, request=request)


@router.post(
    "/games/{game_id}/review/reject", response_model=GameDetailView, dependencies=[staff_only]
)
async def reject(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: ReviewRequest
) -> GameDetailView:
    """Reject with a mandatory explanation.

    A developer told only "rejected" has nothing to fix and cannot write a meaningful
    appeal, so the note is enforced in the domain rather than left optional here.
    """
    return await service.reject(game_id=game_id, support_id=caller.user_id, request=request)


@router.post(
    "/games/{game_id}/suggest-price", response_model=GameDetailView, dependencies=[staff_only]
)
async def suggest_price(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: PriceRequest
) -> GameDetailView:
    """Propose a price. Advisory only — the developer sets the real one."""
    return await service.suggest_price(game_id=game_id, support_id=caller.user_id, request=request)
