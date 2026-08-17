"""Authorisation at the HTTP edge, exercised through the real app.

The domain tests prove a developer cannot edit someone else's game. These prove the
layer in front of it: that a missing token is a 401, a wrong role is a 403, a refresh
token is not a credential, and that the failures come back as RFC 7807 documents rather
than stack traces.

No database is touched — every case here is decided by a dependency before the handler
runs, which is the point of putting authorisation in a dependency.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

SECRET = "test-only-jwt-secret-at-least-32-characters-long"


@pytest.fixture(scope="module")
def client():
    os.environ.update(
        {
            "DATABASE_URL": "postgresql://unused:unused@localhost:5432/unused",
            "JWT_SECRET": SECRET,
            "KAFKA_ENABLED": "false",
            "RUN_MIGRATIONS": "false",
            "ENVIRONMENT": "local",
            "LOG_JSON": "false",
        }
    )
    # Imported here so the environment is in place before the config is constructed.
    from app.bootstrap import build
    from app.config import get_config

    get_config.cache_clear()
    app = build()
    # No lifespan: it would run migrations and connect to Postgres, and nothing these tests
    # assert on gets that far.
    #
    # raise_server_exceptions=False so a request that *does* reach the database fails as a
    # 500 through the app's own handler rather than propagating. Without it, whether this
    # suite passes would depend on whether a Postgres happens to be listening on 5432 —
    # which it is, when the compose stack is up.
    return TestClient(app, raise_server_exceptions=False)


def token(*, role: str = "BASIC_USER", user_id: str = "user-1", typ: str = "access", **extra):
    claims = {
        "sub": user_id,
        "role": role,
        "typ": typ,
        # The verifier requires both, matching the Go services. A token without them is
        # rejected — which is the point, and is why they are here rather than optional.
        "iss": "arcadia-auth",
        "aud": "arcadia",
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        **extra,
    }
    return jwt.encode(claims, SECRET, algorithm="HS256")


def auth(**kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(**kwargs)}"}


# --- liveness is not behind auth -----------------------------------------


def test_liveness_needs_no_token(client):
    response = client.get("/livez")
    assert response.status_code == 200
    assert response.json()["status"] == "UP"


# --- authentication -----------------------------------------------------


def test_a_write_without_a_token_is_rejected(client):
    response = client.post("/v1/games", json={"title": "x", "description": "y"})
    assert response.status_code == 401
    assert response.json()["reason"] == "TOKEN_MISSING"


def test_the_error_is_an_rfc_7807_problem_document(client):
    response = client.post("/v1/games", json={"title": "x"})
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 401
    assert "title" in body and "detail" in body


def test_a_garbage_token_is_rejected(client):
    response = client.post(
        "/v1/games", json={"title": "x"}, headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert response.status_code == 401
    assert response.json()["reason"] == "TOKEN_INVALID"


def test_a_refresh_token_is_not_a_credential(client):
    """A refresh token is long-lived by design.

    Accepting one for an API call would hand out a long-lived API key.
    """
    response = client.post(
        "/v1/games", json={"title": "x"}, headers=auth(role="DEVELOPER", typ="refresh")
    )
    assert response.status_code == 401
    assert response.json()["reason"] == "REFRESH_TOKEN_USED"


def test_a_token_that_does_not_declare_its_type_is_rejected(client):
    """The hole the type check was widened to close.

    The check used to refuse only `typ == "refresh"`, so a token that said nothing about itself
    was taken to be an access token. The auth service spelled the claim `type` rather than `typ`,
    which meant `typ` arrived empty — and its seven-day refresh tokens, carrying a full role, were
    accepted on every endpoint of every service on the platform.

    Written with a long expiry and an ADMIN role on purpose: that is what the real token looked
    like.
    """
    forged = jwt.encode(
        {
            "sub": "user-1",
            "role": "ADMIN",
            # No `typ` at all. `type` is what the issuer sent, and nothing here reads it.
            "type": "refresh",
            "iss": "arcadia-auth",
            "aud": "arcadia",
            "exp": datetime.now(UTC) + timedelta(days=7),
        },
        SECRET,
        algorithm="HS256",
    )
    response = client.post(
        "/v1/games", json={"title": "x"}, headers={"Authorization": f"Bearer {forged}"}
    )
    assert response.status_code == 401
    assert response.json()["reason"] == "WRONG_TOKEN_TYPE"


def test_an_expired_token_is_rejected(client):
    expired = jwt.encode(
        {
            "sub": "user-1",
            "role": "DEVELOPER",
            "iss": "arcadia-auth",
            "aud": "arcadia",
            "exp": datetime.now(UTC) - timedelta(hours=1),
        },
        SECRET,
        algorithm="HS256",
    )
    response = client.post(
        "/v1/games", json={"title": "x"}, headers={"Authorization": f"Bearer {expired}"}
    )
    assert response.status_code == 401
    assert response.json()["reason"] == "TOKEN_EXPIRED"


def test_a_token_signed_with_the_wrong_key_is_rejected(client):
    forged = jwt.encode(
        {
            "sub": "user-1",
            "role": "ADMIN",
            "iss": "arcadia-auth",
            "aud": "arcadia",
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        "a-different-secret-that-is-also-32-chars",
        algorithm="HS256",
    )
    response = client.post(
        "/v1/games", json={"title": "x"}, headers={"Authorization": f"Bearer {forged}"}
    )
    assert response.status_code == 401


def test_an_unknown_role_is_rejected(client):
    response = client.post("/v1/games", json={"title": "x"}, headers=auth(role="SUPERUSER"))
    assert response.status_code == 401
    assert response.json()["reason"] == "TOKEN_INVALID"


# --- role checks --------------------------------------------------------


def test_a_basic_user_cannot_register_a_game(client):
    response = client.post(
        "/v1/games", json={"title": "x", "description": "y"}, headers=auth(role="BASIC_USER")
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "ROLE_REQUIRED"


def test_a_developer_cannot_review_their_own_game(client):
    """Reviewing is Support's job. A developer approving their own submission would make
    the review step decorative."""
    response = client.post(
        "/v1/games/game-1/review/approve",
        json={"note": "looks fine to me"},
        headers=auth(role="DEVELOPER"),
    )
    assert response.status_code == 403


def test_a_developer_cannot_suggest_a_price(client):
    response = client.post(
        "/v1/games/game-1/suggest-price",
        json={"amount_minor": 1000},
        headers=auth(role="DEVELOPER"),
    )
    assert response.status_code == 403


def test_a_developer_cannot_publish_a_game(client):
    """Staff confirm the price and publish. The developer is refused here."""
    response = client.post("/v1/games/game-1/publish", headers=auth(role="DEVELOPER"))
    assert response.status_code == 403


def test_support_cannot_accept_a_price(client):
    response = client.post("/v1/games/game-1/price/accept", headers=auth(role="SUPPORT"))
    assert response.status_code == 403


def test_support_cannot_reject_a_price(client):
    response = client.post(
        "/v1/games/game-1/price/reject",
        json={"amount_minor": 1000},
        headers=auth(role="SUPPORT"),
    )
    assert response.status_code == 403


def test_support_cannot_set_the_final_price(client):
    response = client.post(
        "/v1/games/game-1/price", json={"amount_minor": 1000}, headers=auth(role="SUPPORT")
    )
    assert response.status_code == 403


def test_a_basic_user_cannot_see_the_review_queue(client):
    response = client.get("/v1/review-queue", headers=auth(role="BASIC_USER"))
    assert response.status_code == 403


# --- reading someone else's data ----------------------------------------


def test_a_user_cannot_read_another_users_library(client):
    response = client.get("/v1/users/someone-else/library", headers=auth(user_id="user-1"))
    assert response.status_code == 403
    assert response.json()["reason"] == "FOREIGN_SUBJECT"


def test_a_user_cannot_ask_about_another_users_ownership(client):
    response = client.get(
        "/v1/games/game-1/saleability?buyer_id=someone-else", headers=auth(user_id="user-1")
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "FOREIGN_SUBJECT"


def test_a_service_token_with_the_scope_gets_past_authorisation(client):
    """The order service needs this for a gift: the recipient is not the buyer.

    With the scope the request passes the authorisation check and goes on to the
    database, which these tests deliberately do not provide — so the assertion is that
    it is *not* refused, rather than that it succeeds.
    """
    response = client.get(
        "/v1/games/game-1/saleability?buyer_id=recipient-1",
        headers=auth(user_id="order-service", scopes=["catalog:read"]),
    )
    assert response.status_code != 403


# --- request validation -------------------------------------------------


def test_an_unknown_field_is_rejected_rather_than_ignored(client):
    """``extra="forbid"`` on the request models.

    A client sending "titel" should be told, not silently have a game registered with an
    empty title.
    """
    response = client.post(
        "/v1/games",
        json={"title": "x", "description": "y", "titel": "typo"},
        headers=auth(role="DEVELOPER"),
    )
    assert response.status_code == 400
    assert response.json()["reason"] == "VALIDATION_FAILED"


def test_a_negative_price_is_rejected_at_the_edge(client):
    response = client.post(
        "/v1/games/game-1/price", json={"amount_minor": -5}, headers=auth(role="DEVELOPER")
    )
    assert response.status_code == 400


def test_an_oversized_page_is_rejected(client):
    """The page cap is a denial-of-service guard, so it is enforced, not clamped."""
    response = client.get("/v1/games?limit=100000")
    assert response.status_code == 400
