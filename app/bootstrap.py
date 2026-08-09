"""The only place that chooses concrete infrastructure.

Everything above this file talks to protocols. This is where a protocol becomes
PostgreSQL, an outbox becomes Kafka, and "now" becomes the system clock. Swapping any
of them is an edit here and nowhere else — which is the practical payoff of the
dependency rule, not just its theory.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import redis.asyncio as redis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.adapters.inbound.consumer import Handlers
from app.adapters.inbound.rest import games, library, workflow
from app.adapters.outbound.publisher import OutboxPublisher
from app.adapters.outbound.repositories import (
    PostgresGameRepository,
    PostgresOwnershipRepository,
)
from app.application.game_service import GameService
from app.application.ownership_service import OwnershipService
from app.application.workflow_service import WorkflowService
from app.config import Config, get_config
from app.platform import health, kafka, migrate
from app.platform import logging as logx
from app.platform.auth import Verifier
from app.platform.cache import Cache
from app.platform.db import UnitOfWork, create_engine, create_session_factory, strip_asyncpg_dsn
from app.platform.events import new_id
from app.platform.http import (
    install_error_handlers,
    install_middleware,
    install_operational_routes,
)
from app.platform.outbox import Dispatcher

logger = logging.getLogger(__name__)

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


class SystemClock:
    """UTC, always. A local timezone in a stored timestamp is a bug waiting for
    a daylight-saving transition."""

    def now(self) -> datetime:
        return datetime.now(UTC)


def build(config: Config | None = None) -> FastAPI:
    cfg = config or get_config()

    logx.configure(
        service=cfg.service_name,
        version=cfg.service_version,
        level=cfg.log_level,
        json_format=cfg.log_json,
    )

    engine = create_engine(
        cfg.database_url,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        echo=cfg.db_echo,
    )
    sessions = create_session_factory(engine)
    uow = UnitOfWork(sessions)

    redis_client = redis.from_url(cfg.redis_url, decode_responses=True) if cfg.redis_url else None
    cache = Cache(redis_client, prefix=cfg.service_name, default_ttl=cfg.cache_ttl_seconds)

    game_repo = PostgresGameRepository()
    ownership_repo = PostgresOwnershipRepository()
    publisher = OutboxPublisher(
        producer_name=cfg.service_name, game_events_topic=cfg.topic_game_events
    )
    clock = SystemClock()

    game_service = GameService(
        uow=uow, games=game_repo, publisher=publisher, clock=clock, new_id=new_id
    )
    workflow_service = WorkflowService(
        uow=uow,
        games=game_repo,
        publisher=publisher,
        clock=clock,
        new_id=new_id,
        currency=cfg.currency,
    )
    ownership_service = OwnershipService(
        uow=uow,
        games=game_repo,
        ownerships=ownership_repo,
        publisher=publisher,
        clock=clock,
        new_id=new_id,
    )

    producer = kafka.Producer(cfg.kafka_brokers, cfg.service_name) if cfg.kafka_enabled else None
    dispatcher = (
        Dispatcher(
            sessions,
            producer,
            interval=cfg.outbox_interval_seconds,
            batch_size=cfg.outbox_batch_size,
        )
        if producer is not None
        else None
    )
    consumer: kafka.Consumer | None = None

    probes = health.Registry(service=cfg.service_name, version=cfg.service_version)

    async def check_database() -> None:
        async with sessions() as session:
            await session.execute(text("SELECT 1"))

    probes.add("postgres", check_database, critical=True)

    if redis_client is not None:

        async def check_cache() -> None:
            await redis_client.ping()

        # Non-critical: the cache fails open in Cache.get_or_set, so losing Redis
        # makes the catalogue slower, never unavailable.
        probes.add("cache", check_cache, critical=False)

    if producer is not None:

        async def check_outbox() -> None:
            # Not "is Kafka reachable" — a growing outbox is the symptom that matters,
            # and it stays visible whether the broker is down or the dispatcher is
            # wedged.
            backlog = await dispatcher.backlog()  # type: ignore[union-attr]
            if backlog > 5_000:
                raise RuntimeError(f"outbox backlog is {backlog}")

        # Non-critical: events queue durably in the table and drain when the broker
        # returns. Failing readiness here would take the catalogue offline because a
        # broker hiccupped.
        probes.add("outbox", check_outbox, critical=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if cfg.run_migrations:
            applied = await migrate.run(strip_asyncpg_dsn(cfg.database_url), MIGRATIONS)
            logger.info("migrations up to date", extra={"applied": applied})

        if producer is not None:
            await producer.start()
            if cfg.kafka_ensure_topics:
                await kafka.ensure_topics(
                    cfg.kafka_brokers,
                    cfg.owned_topics,
                    partitions=cfg.kafka_topic_partitions,
                    replication=cfg.kafka_topic_replication,
                )
            await dispatcher.start()  # type: ignore[union-attr]

            nonlocal consumer
            consumer = kafka.Consumer(
                cfg.kafka_brokers,
                topic=cfg.topic_catalog_commands,
                group_id=cfg.consumer_group,
                router=Handlers(ownership_service).catalog_commands_router(),
                producer=producer,
            )
            await consumer.start()

        logger.info(
            "catalog-service started",
            extra={
                "environment": cfg.environment,
                "kafka": cfg.kafka_enabled,
                "port": cfg.http_port,
            },
        )
        try:
            yield
        finally:
            # Stop taking new work before stopping what drains it, so nothing is left
            # half-processed: consumer first, then dispatcher, then the producer they
            # both use.
            if consumer is not None:
                await consumer.stop()
            if dispatcher is not None:
                await dispatcher.stop()
            if producer is not None:
                await producer.stop()
            if redis_client is not None:
                await redis_client.aclose()
            await engine.dispose()
            logger.info("catalog-service stopped")

    app = FastAPI(
        title="Arcadia Catalog Service",
        version=cfg.service_version,
        description=(
            "Game publishing and ownership. Developers register games, Support reviews "
            "them, developers price and publish them, and the purchase saga grants "
            "entitlements here."
        ),
        lifespan=lifespan,
        docs_url="/docs" if not cfg.is_production else None,
        redoc_url=None,
    )

    app.state.config = cfg
    app.state.verifier = Verifier(
        secret=cfg.jwt_secret,
        public_key=cfg.jwt_public_key,
        algorithm=cfg.jwt_algorithm,
        issuer=cfg.jwt_issuer,
        audience=cfg.jwt_audience,
    )
    app.state.game_service = game_service
    app.state.workflow_service = workflow_service
    app.state.ownership_service = ownership_service
    app.state.cache = cache
    app.state.uow = uow
    app.state.sessions = sessions

    # if cfg.cors_origins:
    #     app.add_middleware(
    #         CORSMiddleware,
    #         allow_origins=cfg.cors_origins,
    #         allow_credentials=True,
    #         allow_methods=["GET", "POST", "PATCH", "DELETE"],
    #         allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Correlation-ID"],
    #     )

    install_middleware(app, service=cfg.service_name)
    install_error_handlers(app)
    install_operational_routes(app, readiness=probes.report)

    app.include_router(games.router)
    app.include_router(workflow.router)
    app.include_router(library.router)

    return app
