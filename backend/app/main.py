import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.analysis_routes import router as analysis_router
from app.api.analytics_routes import router as analytics_router
from app.api.auth_routes import router as auth_router
from app.api.incident_routes import router as incident_router
from app.api.monitoring_routes import router as monitoring_router
from app.api.recovery_routes import router as recovery_router
from app.api.routes import router
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.security import SESSION_COOKIE_NAME, valid_dashboard_session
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
app.include_router(auth_router)

# The Render image includes the Vite build so the dashboard and API share one
# origin. Local Docker Compose continues to serve the UI from its Nginx service.
static_dir = os.environ.get("AIOPS_STATIC_DIR")
if static_dir and (Path(static_dir) / "index.html").is_file():
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="dashboard")


@app.middleware("http")
async def protect_dashboard_api(request, call_next):
    if not settings.dashboard_auth_required:
        return await call_next(request)

    path = request.url.path
    public_paths = {
        "/health",
        "/health/db",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/session",
        "/docs",
        "/openapi.json",
        "/redoc",
    }
    if path in public_paths or not path.startswith("/api/"):
        return await call_next(request)
    if not valid_dashboard_session(request.cookies.get(SESSION_COOKIE_NAME), settings):
        return JSONResponse(status_code=401, content={"detail": "Dashboard login required"})
    return await call_next(request)
