"""Signature validation for trusted automation webhooks."""

from __future__ import annotations

import hashlib
import hmac
import re
import time

_TIMESTAMP = re.compile(r"^[0-9]{1,12}$")
_SIGNATURE = re.compile(r"^sha256=[0-9a-f]{64}$")


def verify_deployment_signature(
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    now: int | None = None,
    max_skew_seconds: int = 300,
) -> bool:
    """Verify `sha256=...` over the exact timestamp-dot-body byte sequence."""
    if not secret or not timestamp or not signature or max_skew_seconds < 1:
        return False
    if not _TIMESTAMP.fullmatch(timestamp) or not _SIGNATURE.fullmatch(signature):
        return False
    timestamp_value = int(timestamp)
    current_time = int(time.time()) if now is None else int(now)
    if abs(current_time - timestamp_value) > max_skew_seconds:
        return False
    message = timestamp.encode("ascii") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(signature, expected)
