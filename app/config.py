"""Catalog service configuration."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field

from app.platform.config import BaseConfig, CsvList


class Config(BaseConfig):
    service_name: str = "catalog-service"
    http_port: int = 8082

    # ISO-4217 code used when a price arrives without one. Every amount on the
    # platform is an integer count of this currency's minor unit.
    currency: str = "IRR"

    # --- kafka topics ----------------------------------------------------
    #
    # Named rather than derived, so a topic can be renamed in one environment without a
    # code change, and so the set this service touches is visible in one place.
    topic_game_events: str = "game-events"
    topic_catalog_commands: str = "catalog-commands"
    consumer_group: str = "catalog-service"

    @property
    def owned_topics(self) -> list[str]:
        """Topics created at boot.

        Broker-side auto-creation is off, so a typo fails loudly here instead of
        silently creating a topic nobody reads.
        """
        return [
            self.topic_game_events,
            self.topic_catalog_commands,
            f"{self.topic_catalog_commands}.dlq",
        ]

    # CsvList, not list[str]: redeclaring the field here would otherwise discard the
    # NoDecode annotation it carries in BaseConfig, and CORS_ORIGINS=a,b would fail to
    # parse at boot.
    # cors_origins: CsvList = Field(default_factory=lambda: ["http://localhost:3000"])

    # --- read-through cache ------------------------------------------------
    # Empty disables it outright — the storefront reads correctly with no Redis
    # running, just slower under repeated load. Never required to boot.
    redis_url: str = ""
    cache_ttl_seconds: int = 30


@lru_cache
def get_config() -> Config:
    """Load once. Validation failures surface at boot, not on the first request."""
    return Config()  # type: ignore[call-arg]
