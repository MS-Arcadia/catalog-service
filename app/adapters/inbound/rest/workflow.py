"""Publishing workflow endpoints.

Support suggests a price. The developer accepts it or counters with another.
Staff then publish — the game does not go on sale until that confirmation.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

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
    OpenPreordersRequest,
    Page,
    PriceRequest,
    PromotionDecisionRequest,
    ProposePromotionRequest,
    ReviewRequest,
    WithdrawRequest,
)
from app.platform import errors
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


@router.post(
    "/games/{game_id}/price/accept",
    response_model=GameDetailView,
    dependencies=[developer_only],
)
async def accept_price(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str
) -> GameDetailView:
    """Take Support's suggested price. Staff still have to publish."""
    return await service.accept_price(game_id=game_id, developer_id=caller.user_id)


@router.post(
    "/games/{game_id}/price/reject",
    response_model=GameDetailView,
    dependencies=[developer_only],
)
async def reject_price(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: PriceRequest
) -> GameDetailView:
    """Refuse the suggestion and name the price the developer will sell at."""
    return await service.reject_price(
        game_id=game_id, developer_id=caller.user_id, request=request
    )


@router.post("/games/{game_id}/price", response_model=GameDetailView, dependencies=[developer_only])
async def set_final_price(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: PriceRequest
) -> GameDetailView:
    """Change the price of a listing that is already on sale.

    The first price is set by accept/reject, not here.
    """
    return await service.set_final_price(
        game_id=game_id, developer_id=caller.user_id, request=request
    )


@router.post(
    "/games/{game_id}/publish", response_model=GameDetailView, dependencies=[staff_only]
)
async def publish(service: WorkflowServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    """Put the game on sale after the developer has answered the suggested price."""
    return await service.publish(game_id=game_id, staff_id=caller.user_id)


# --- Support's side -----------------------------------------------------


@router.get("/review-queue", response_model=Page[GameView], dependencies=[staff_only])
async def review_queue(service: GameServiceDep, page: PageDep) -> Page[GameView]:
    """Everything waiting on staff: review, appeal, or a price ready to publish."""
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
    """Propose a price. The developer accepts it or counters; staff then publish."""
    return await service.suggest_price(game_id=game_id, support_id=caller.user_id, request=request)


# --- taking a game off sale ---------------------------------------------


@router.post("/games/{game_id}/withdraw", response_model=GameDetailView)
async def withdraw(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, request: WithdrawRequest
) -> GameDetailView:
    """Stop selling a game.

    Either the developer — retiring a title — or staff, acting on a report. One endpoint
    rather than two, because it is the same operation and who did it is recorded either way.

    **Existing owners keep their entitlement.** They paid for it. This stops new purchases.
    """
    if not (caller.is_staff or caller.role is Role.DEVELOPER):
        raise errors.permission_denied(
            "only the developer or staff can withdraw a game", reason="ROLE_REQUIRED"
        )
    return await service.withdraw(
        game_id=game_id,
        actor_id=caller.user_id,
        is_staff=caller.is_staff,
        request=request,
    )


@router.post(
    "/games/{game_id}/relist", response_model=GameDetailView, dependencies=[developer_only]
)
async def relist(service: WorkflowServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    """Put a withdrawn game back on sale.

    The developer's call even where Support withdrew it: Support's remedy for content it
    objects to is to withdraw it again, not to hold the listing hostage.
    """
    return await service.relist(game_id=game_id, developer_id=caller.user_id)


# --- promotions ---------------------------------------------------------
#
# Requirement 1.9's two halves, as two endpoints: Support proposes, the developer decides.


@router.post(
    "/games/{game_id}/promotions",
    response_model=GameDetailView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[staff_only],
)
async def propose_promotion(
    service: WorkflowServiceDep,
    caller: CallerDep,
    game_id: str,
    request: ProposePromotionRequest,
) -> GameDetailView:
    """Propose a discount, or make the game free. Requirement 1.9.

    Nothing changes for a buyer until the developer approves. `discount_bps` is basis points:
    2000 is 20% off, 10000 makes it free.
    """
    return await service.propose_promotion(
        game_id=game_id, support_id=caller.user_id, request=request
    )


@router.post(
    "/games/{game_id}/promotions/{promotion_id}/approve",
    response_model=GameDetailView,
    dependencies=[developer_only],
)
async def approve_promotion(
    service: WorkflowServiceDep,
    caller: CallerDep,
    game_id: str,
    promotion_id: str,
    request: PromotionDecisionRequest,
) -> GameDetailView:
    """The developer agrees. The discount takes effect inside its window."""
    return await service.decide_promotion(
        game_id=game_id,
        promotion_id=promotion_id,
        developer_id=caller.user_id,
        approve=True,
        request=request,
    )


@router.post(
    "/games/{game_id}/promotions/{promotion_id}/reject",
    response_model=GameDetailView,
    dependencies=[developer_only],
)
async def reject_promotion(
    service: WorkflowServiceDep,
    caller: CallerDep,
    game_id: str,
    promotion_id: str,
    request: PromotionDecisionRequest,
) -> GameDetailView:
    """The developer declines. The price is unchanged."""
    return await service.decide_promotion(
        game_id=game_id,
        promotion_id=promotion_id,
        developer_id=caller.user_id,
        approve=False,
        request=request,
    )


@router.delete("/games/{game_id}/promotions/{promotion_id}", response_model=GameDetailView)
async def cancel_promotion(
    service: WorkflowServiceDep, caller: CallerDep, game_id: str, promotion_id: str
) -> GameDetailView:
    """End a promotion early.

    Either side may cancel: whoever notices a discount is wrong should be able to stop it.
    Cancelling one that has already ended changes nothing and is not an error.
    """
    if not (caller.is_staff or caller.role is Role.DEVELOPER):
        raise errors.permission_denied(
            "only the developer or staff can cancel a promotion", reason="ROLE_REQUIRED"
        )
    return await service.cancel_promotion(
        game_id=game_id,
        promotion_id=promotion_id,
        actor_id=caller.user_id,
        is_staff=caller.is_staff,
    )


# --- pre-orders ---------------------------------------------------------


@router.post(
    "/games/{game_id}/preorders", response_model=GameDetailView, dependencies=[developer_only]
)
async def open_preorders(
    service: WorkflowServiceDep,
    caller: CallerDep,
    game_id: str,
    request: OpenPreordersRequest,
) -> GameDetailView:
    """Open pre-orders. Requirement 1.5.

    From `PRICED` — a game already on sale has nothing to pre-order. The order service holds
    the buyer's funds rather than debiting them, and captures at release.
    """
    return await service.open_preorders(
        game_id=game_id, developer_id=caller.user_id, request=request
    )


@router.post(
    "/games/{game_id}/release", response_model=GameDetailView, dependencies=[developer_only]
)
async def release(service: WorkflowServiceDep, caller: CallerDep, game_id: str) -> GameDetailView:
    """Release a pre-ordered game.

    Publishes `GameReleased`, which the order service consumes to capture every hold it placed
    against this game — turning each pre-order into a real purchase.
    """
    return await service.release(game_id=game_id, developer_id=caller.user_id)
