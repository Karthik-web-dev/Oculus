"""Short-lived, signed browser sessions derived from the configured API token."""

from __future__ import annotations

import hashlib
import hmac

SESSION_TTL_SECONDS = 15 * 60
_SESSION_PURPOSE = b"oculus-http-session-v1\0"


def create_session_cookie(api_token: str, *, expires_at: int) -> str:
    key = hmac.new(api_token.encode("utf-8"), _SESSION_PURPOSE, hashlib.sha256).digest()
    payload = str(expires_at)
    signature = hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def validate_session_cookie(api_token: str, cookie: str | None, *, now: int) -> bool:
    if not api_token or not cookie:
        return False
    try:
        expires_text, supplied_signature = cookie.split(".", 1)
        expires_at = int(expires_text)
    except (ValueError, AttributeError):
        return False
    if expires_at <= now or expires_at > now + SESSION_TTL_SECONDS:
        return False
    expected = create_session_cookie(api_token, expires_at=expires_at).split(".", 1)[1]
    return hmac.compare_digest(supplied_signature, expected)
