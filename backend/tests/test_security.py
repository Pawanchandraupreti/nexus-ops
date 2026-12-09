from pydantic import SecretStr

from app.core.config import Settings
from app.security import create_dashboard_session, valid_dashboard_session


def settings() -> Settings:
    return Settings(aiops_operator_token=SecretStr("x" * 48), dashboard_auth_required=True)


def test_dashboard_session_accepts_valid_signature() -> None:
    current = 1_800_000_000
    cookie = create_dashboard_session("x" * 48, now=current)

    assert valid_dashboard_session(cookie, settings(), now=current + 10)


def test_dashboard_session_rejects_tampered_or_expired_cookie() -> None:
    current = 1_800_000_000
    cookie = create_dashboard_session("x" * 48, now=current)

    assert not valid_dashboard_session(cookie + "0", settings(), now=current + 10)
    assert not valid_dashboard_session(cookie, settings(), now=current + 12 * 60 * 60)
    assert not valid_dashboard_session(None, settings(), now=current)


def test_dashboard_session_rejects_expiration_beyond_ttl() -> None:
    current = 1_800_000_000
    cookie = create_dashboard_session("x" * 48, now=current, ttl_seconds=24 * 60 * 60)

    assert not valid_dashboard_session(cookie, settings(), now=current)
