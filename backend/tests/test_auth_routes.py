from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.auth_routes import router
from app.core.config import Settings, get_settings

OPERATOR_TOKEN = "operator-token-" + "x" * 40


def create_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_settings] = lambda: Settings(
        aiops_operator_token=SecretStr(OPERATOR_TOKEN), dashboard_auth_required=True
    )
    return TestClient(app, base_url="https://testserver")


def test_login_sets_secure_http_only_cookie_and_session_confirms_it() -> None:
    with create_client() as client:
        response = client.post("/api/v1/auth/login", json={"token": OPERATOR_TOKEN})

        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "secure" in cookie
        assert "samesite=strict" in cookie
        assert client.get("/api/v1/auth/session").json() == {"authenticated": True}


def test_login_rejects_invalid_token_without_disclosing_it() -> None:
    with create_client() as client:
        response = client.post("/api/v1/auth/login", json={"token": "z" * 48})

        assert response.status_code == 401
        assert "z" * 48 not in response.text


def test_login_rejects_short_tokens() -> None:
    with create_client() as client:
        response = client.post("/api/v1/auth/login", json={"token": "short"})

        assert response.status_code == 422
