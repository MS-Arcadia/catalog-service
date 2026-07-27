"""The outbox publisher.

Implements ``EventPublisher`` by appending to the outbox table using the caller's
session, which is the entire trick: the event and the state change share one commit.

Which topic an event goes to is decided here rather than by the use cases. Routing is
infrastructure — the workflow service should say "the game was published", not "put this
on game-events".
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.application import events as ev
from app.platform import outbox
from app.platform.events import EnvelopeFactory
from app.platform.logging import correlation_id_var


class OutboxPublisher:
    def __init__(self, *, producer_name: str, game_events_topic: str) -> None:
        self._factory = EnvelopeFactory(producer_name)
        self._game_events_topic = game_events_topic

    def topic_for(self, event_type: str) -> str:
        """Every event this service owns goes on game-events.

        Ownership events included: §7.4 of the architecture document puts
        ``OwnershipGranted``/``Revoked`` on the same topic as the game they concern, so
        a consumer building a library read-model subscribes to one topic and sees both
        the game and who owns it, in order.
        """
        return self._game_events_topic

    async def enqueue(
        self,
        session: AsyncSession,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any],
        topic: str = "",
        causation_id: str = "",
    ) -> None:
        envelope = self._factory.build(
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload,
            # The correlation id set by the HTTP middleware or the Kafka consumer is
            # carried onward, so one purchase's log lines join up across every service
            # it touches.
            correlation_id=correlation_id_var.get(),
            trace_id=correlation_id_var.get(),
            causation_id=causation_id,
        )
        await outbox.enqueue(session, topic or self.topic_for(event_type), envelope)


__all__ = ["OutboxPublisher", "ev"]
