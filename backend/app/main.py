from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.analysis_routes import router as analysis_router
from app.api.analytics_routes import router as analytics_router
from app.api.incident_routes import router as incident_router
from app.api.monitoring_routes import router as monitoring_router
from app.api.recovery_routes import router as recovery_router
from app.api.routes import router
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.ai.analysis import AIAnalysisService, IncidentAnalysisStore
from app.services.ai.gemini import GeminiAnalysisProvider
from app.services.incidents import IncidentDetectionService, IncidentStore
from app.services.monitoring import MonitoringService
from app.services.remediation import RecoveryStore, RemediationService

settings = get_settings()


@asynccontextmanager
async def lifespan(application: FastAPI):
    incident_store = IncidentStore(SessionLocal)
    analysis_store = IncidentAnalysisStore(SessionLocal)
    recovery_store = RecoveryStore(SessionLocal)
    detector = IncidentDetectionService(incident_store, settings=settings)
    remediation_service = RemediationService(incident_store, recovery_store, settings)
    analysis_service = AIAnalysisService(
        incident_store,
        analysis_store,
        provider_factory=lambda: GeminiAnalysisProvider(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            timeout_seconds=settings.ai_analysis_timeout_seconds,
            max_retries=settings.ai_analysis_max_retries,
        ),
    )
    service = MonitoringService(
        interval_seconds=settings.monitoring_interval_seconds,
        on_snapshot=detector.process_snapshot,
    )
    application.state.incident_store = incident_store
    application.state.incident_detection_service = detector
    application.state.ai_analysis_service = analysis_service
    application.state.recovery_store = recovery_store
    application.state.remediation_service = remediation_service
    application.state.monitoring_service = service
    await service.start()
    try:
        yield
    finally:
        await service.stop()
        detector.close()
        analysis_service.close()
        remediation_service.close()


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(monitoring_router)
app.include_router(incident_router)
app.include_router(analysis_router)
app.include_router(recovery_router)
app.include_router(analytics_router)
