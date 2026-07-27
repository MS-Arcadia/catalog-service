"""The Kafka inbound adapter: the asynchronous half of this service's API.

The order service's purchase saga drives ownership from here. Both handlers are
idempotent, because Kafka delivers at least once and a duplicated grant would either
create a second entitlement or falsely report the game as already owned — and the
second of those refunds a purchase that actually succeeded.
"""

from __future__ import annotations

import logging

from app.application import events as ev
from app.application.ownership_service import OwnershipService
from app.platform import errors
from app.platform.events import Envelope
from app.platform.kafka import Router

logger = logging.getLogger(__name__)


class Handlers:
    def __init__(self, ownerships: OwnershipService) -> None:
        self._ownerships = ownerships

    def catalog_commands_router(self) -> Router:
        """Handles the catalog-commands topic.

        ``dead_letter_unknown`` is on. This is a dedicated command topic, so a message
        nobody handles means another service is issuing a command this version does not
        implement — a contract violation worth an operator's attention rather than
        something to swallow silently.
        """
        return (
            Router(dead_letter_unknown=True)
            .on(ev.CMD_GRANT_OWNERSHIP, self.handle_grant)
            .on(ev.CMD_REVOKE_OWNERSHIP, self.handle_revoke)
        )

    async def handle_grant(self, envelope: Envelope) -> None:
        payload = envelope.payload
        order_id = _require(payload, "order_id", envelope)
        game_id = _require(payload, "game_id", envelope)
        # The recipient, which for a gift is not the buyer. Falling back to buyer_id
        # would silently give a gift to the person who paid for it.
        owner_id = str(payload.get("recipient_id") or payload.get("owner_id") or "")
        if not owner_id:
            raise errors.invalid_argument(
                f"{envelope.event_type} carried no recipient_id", reason="MISSING_RECIPIENT"
            )

        gifted_by = str(payload.get("gifted_by") or "")
        buyer_id = str(payload.get("buyer_id") or "")
        if not gifted_by and buyer_id and buyer_id != owner_id:
            gifted_by = buyer_id

        logger.info(
            "granting ownership",
            extra={"order_id": order_id, "game_id": game_id, "owner_id": owner_id},
        )
        await self._ownerships.grant(
            order_id=order_id,
            game_id=game_id,
            owner_id=owner_id,
            gifted_by=gifted_by,
            causation_id=envelope.event_id,
        )

    async def handle_revoke(self, envelope: Envelope) -> None:
        order_id = _require(envelope.payload, "order_id", envelope)
        logger.info("revoking ownership", extra={"order_id": order_id})
        await self._ownerships.revoke(order_id=order_id, causation_id=envelope.event_id)


def _require(payload: dict, field: str, envelope: Envelope) -> str:
    value = str(payload.get(field) or "")
    if not value:
        # Permanent: the same bytes will be just as invalid next time, so this is
        # dead-lettered rather than retried.
        raise errors.invalid_argument(
            f"{envelope.event_type} carried no {field}", reason="MISSING_FIELD"
        )
    return value
