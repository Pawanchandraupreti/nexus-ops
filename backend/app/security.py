"""Signed, short-lived same-origin dashboard sessions for public hosting."""

import hashlib
import hmac
import time

from app.core.config import Settings

SESSION_COOKIE_NAME = "nexus_ops_session"
SESSION_TTL_SECONDS = 12 * 60 * 60


def create_dashboard_session(
    secret: str, *, now: int | None = None, ttl_seconds: int = SESSION_TTL_SECONDS
) -> str:
    expires = (int(time.time()) if now is None else now) + ttl_seconds
    payload = f"nexus-ops:{expires}"
    signature = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256)
    return f"{expires}.{signature.hexdigest()}"


def valid_dashboard_session(
    cookie: str | None,
    settings: Settings,
    *,
    now: int | None = None,
) -> bool:
    if not cookie or settings.aiops_operator_token is None:
        return False
    try:
        expires_text, provided_signature = cookie.split(".", maxsplit=1)
        expires = int(expires_text)
    except (ValueError, TypeError):
        return False

    current_time = int(time.time()) if now is None else now
    if expires <= current_time or expires > current_time + SESSION_TTL_SECONDS:
        return False
    expected = create_dashboard_session(
        settings.aiops_operator_token.get_secret_value(), now=expires - SESSION_TTL_SECONDS
    )
    expected_signature = expected.split(".", maxsplit=1)[1]
    return hmac.compare_digest(provided_signature, expected_signature)
