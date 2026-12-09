from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from app.schemas.incidents import IncidentRead
from app.services.incidents import IncidentStore

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


def get_store(request: Request) -> IncidentStore:
    return request.app.state.incident_store


@router.get("", response_model=list[IncidentRead])
def list_incidents(
    request: Request,
    status: Annotated[str | None, Query(pattern="^(open|resolved)$")] = None,
    category: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    container_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[IncidentRead]:
    return get_store(request).list(
        status=status, category=category, container_id=container_id, limit=limit
    )


@router.get("/{incident_id}", response_model=IncidentRead)
def incident_detail(request: Request, incident_id: str) -> IncidentRead:
    incident = get_store(request).get(incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident
