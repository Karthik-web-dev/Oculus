from __future__ import annotations

import time

import pytest
from oculus.auth import (
    SESSION_TTL_SECONDS,
    create_session_cookie,
    validate_session_cookie,
)
from oculus.config import validate_production_configuration


def test_signed_session_cookie_is_short_lived_and_tamper_evident():
    token = "high-entropy-api-token"
    now = int(time.time())
    cookie = create_session_cookie(token, expires_at=now + SESSION_TTL_SECONDS)

    assert validate_session_cookie(token, cookie, now=now)
    assert not validate_session_cookie("different-token", cookie, now=now)
    assert not validate_session_cookie(token, cookie + "x", now=now)
    assert not validate_session_cookie(token, cookie, now=now + SESSION_TTL_SECONDS)
    assert not validate_session_cookie(token, create_session_cookie(token, expires_at=now + SESSION_TTL_SECONDS + 1), now=now)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"deployment_mode": "production", "api_token": "", "database_url": "postgresql+psycopg://db", "allow_private_targets": False}, "OCULUS_API_TOKEN"),
        ({"deployment_mode": "production", "api_token": "s" * 32, "database_url": "sqlite:///local.db", "allow_private_targets": False}, "PostgreSQL"),
        ({"deployment_mode": "production", "api_token": "s" * 32, "database_url": "postgresql+psycopg://db", "allow_private_targets": True}, "OCULUS_ALLOW_PRIVATE_TARGETS"),
    ],
)
def test_production_configuration_fails_closed(config, message):
    with pytest.raises(RuntimeError, match=message):
        validate_production_configuration(type("Config", (), config)())


def test_production_configuration_requires_browser_egress_proxy():
    config = {
        "deployment_mode": "production",
        "api_token": "s" * 32,
        "database_url": "postgresql+psycopg://db",
        "allow_private_targets": False,
    }
    with pytest.raises(RuntimeError, match="OCULUS_BROWSER_PROXY_URL"):
        validate_production_configuration(type("Config", (), config)())
    config["browser_proxy_url"] = "http://egress-proxy:3128"
    validate_production_configuration(type("Config", (), config)())


def test_development_configuration_preserves_local_open_mode():
    validate_production_configuration(type("Config", (), {"deployment_mode": "development"})())
