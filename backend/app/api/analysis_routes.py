import asyncio

from fastapi import APIRouter, HTTPException, Request

from app.schemas.incidents import IncidentAnalysisRead
from app.services.ai.analysis import AIAnalysisService, AnalysisIncidentNotFound
from app.services.ai.provider import AIConfigurationError, AIProviderError
from app.services.incidents import IncidentStore

router = APIRouter(prefix="/api/v1/incidents", tags=["AI analysis"])


def get_analysis_service(request: Request) -> AIAnalysisService:
    return request.app.state.ai_analysis_service


@router.post("/{incident_id}/analyze", response_model=IncidentAnalysisRead)
async def analyze_incident(request: Request, incident_id: str) -> IncidentAnalysisRead:
    try:
        return await get_analysis_service(request).analyze(incident_id)
    except AnalysisIncidentNotFound as exc:
        raise HTTPException(status_code=404, detail="Incident not found") from exc
    except AIConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Incident analysis could not be stored"
        ) from exc


@router.get("/{incident_id}/analysis", response_model=IncidentAnalysisRead)
async def latest_incident_analysis(request: Request, incident_id: str) -> IncidentAnalysisRead:
    incident_store: IncidentStore = request.app.state.incident_store
    if await asyncio.to_thread(incident_store.get, incident_id) is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    analysis = await get_analysis_service(request).latest(incident_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return analysis
