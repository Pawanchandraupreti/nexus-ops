import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from app.core.config import Settings, get_settings
from app.security import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_dashboard_session,
    valid_dashboard_session,
)

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])


class LoginRequest(BaseModel):
    token: SecretStr = Field(min_length=32, max_length=512)


class SessionStatus(BaseModel):
    authenticated: bool


@router.post("/login", response_model=SessionStatus)
def login(
    payload: LoginRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionStatus:
    expected = settings.aiops_operator_token
    supplied = payload.token.get_secret_value()
    if expected is None or not expected.get_secret_value():
        raise HTTPException(status_code=503, detail="Dashboard authentication is not configured")
    if not secrets.compare_digest(supplied, expected.get_secret_value()):
        raise HTTPException(status_code=401, detail="Invalid dashboard access token")

    session = create_dashboard_session(expected.get_secret_value())
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.dashboard_auth_required,
        samesite="strict",
        path="/",
    )
    return SessionStatus(authenticated=True)


@router.post("/logout", response_model=SessionStatus)
def logout(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionStatus:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        secure=settings.dashboard_auth_required,
        samesite="strict",
        path="/",
    )
    return SessionStatus(authenticated=False)


@router.get("/session", response_model=SessionStatus)
def session_status(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionStatus:
    if not settings.dashboard_auth_required:
        return SessionStatus(authenticated=True)
    if not valid_dashboard_session(request.cookies.get(SESSION_COOKIE_NAME), settings):
        raise HTTPException(status_code=401, detail="Dashboard login required")
    return SessionStatus(authenticated=True)
