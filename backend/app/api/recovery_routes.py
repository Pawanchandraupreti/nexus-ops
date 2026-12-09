import logging
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.schemas.incidents import RecoveryAttemptRead, RecoveryRequest
from app.security import SESSION_COOKIE_NAME, valid_dashboard_session
from app.services.incidents import IncidentStore
from app.services.remediation import (
    RecoveryNotFound,
    RecoveryRejected,
    RecoveryStore,
    RemediationService,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/incidents", tags=["recovery"])
bearer_scheme = HTTPBearer(auto_error=False)


def authenticated_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
    request: Request = None,
) -> str:
    expected: SecretStr | None = settings.aiops_operator_token
    if expected is None or not expected.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recovery authentication is not configured",
        )
    cookie_session_valid = bool(
        request and valid_dashboard_session(request.cookies.get(SESSION_COOKIE_NAME), settings)
    )
    supplied = credentials.credentials if credentials is not None else ""
    if not cookie_session_valid and (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not secrets.compare_digest(supplied, expected.get_secret_value())
    ):
        logger.warning("Unauthorized recovery API request")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid operator authentication is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return settings.recovery_operator_name


def get_remediation(request: Request) -> RemediationService:
    return request.app.state.remediation_service


def get_recovery_store(request: Request) -> RecoveryStore:
    return request.app.state.recovery_store


@router.post("/{incident_id}/recover", response_model=RecoveryAttemptRead)
async def recover_incident(
    request: Request,
    incident_id: str,
    payload: RecoveryRequest,
    operator: Annotated[str, Depends(authenticated_operator)],
) -> RecoveryAttemptRead:
    try:
        return await get_remediation(request).restart(
            incident_id,
            payload,
            initiated_by=operator,
        )
    except RecoveryNotFound as exc:
        raise HTTPException(status_code=404, detail="Incident not found") from exc
    except RecoveryRejected as exc:
        if exc.attempt is not None:
            logger.warning(
                "Recovery attempt %s rejected (%s)",
                exc.attempt.id,
                exc.attempt.outcome,
            )
        code = 403 if "allowlist" in str(exc).lower() else 409
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.get("/{incident_id}/recovery-attempts", response_model=list[RecoveryAttemptRead])
def recovery_attempts(
    request: Request,
    incident_id: str,
    operator: Annotated[str, Depends(authenticated_operator)],
) -> list[RecoveryAttemptRead]:
    _ = operator  # Authentication is required even though the actor is not a query parameter.
    incident_store: IncidentStore = request.app.state.incident_store
    if incident_store.get(incident_id) is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return get_recovery_store(request).list_for_incident(incident_id)
