import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models.incident import IncidentAnalysis
from app.schemas.incidents import IncidentAnalysisRead, IncidentRead, RootCauseAnalysis
from app.services.ai.provider import (
    AIConfigurationError,
    AnalysisProvider,
)
from app.services.incidents import IncidentStore
from app.services.log_processing import redact_sensitive_text

logger = logging.getLogger(__name__)


class AnalysisIncidentNotFound(Exception):
    """The incident requested for analysis does not exist."""


class IncidentAnalysisStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def save(
        self,
        *,
        incident_id: str,
        provider: str,
        model: str,
        analysis: RootCauseAnalysis,
    ) -> IncidentAnalysisRead:
        created_at = datetime.now(UTC)
        analysis_id = str(uuid.uuid4())
        row = IncidentAnalysis(
            id=analysis_id,
            incident_id=incident_id,
            created_at=created_at,
            provider=provider,
            model=model,
            analysis_json=analysis.model_dump(mode="json"),
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
        return IncidentAnalysisRead(
            **analysis.model_dump(),
            id=analysis_id,
            incident_id=incident_id,
            created_at=created_at,
            provider=provider,
            model=model,
        )

    def latest(self, incident_id: str) -> IncidentAnalysisRead | None:
        with self._session_factory() as session:
            row = session.scalar(
                select(IncidentAnalysis)
                .where(IncidentAnalysis.incident_id == incident_id)
                .order_by(IncidentAnalysis.created_at.desc())
                .limit(1)
            )
            if row is None:
                return None
            return IncidentAnalysisRead.model_validate(
                {
                    **row.analysis_json,
                    "id": row.id,
                    "incident_id": row.incident_id,
                    "created_at": row.created_at,
                    "provider": row.provider,
                    "model": row.model,
                }
            )


class AIAnalysisService:
    """Loads incident evidence, invokes a provider, validates, redacts, and persists output."""

    def __init__(
        self,
        incident_store: IncidentStore,
        analysis_store: IncidentAnalysisStore,
        provider_factory: Callable[[], AnalysisProvider],
    ) -> None:
        self.incident_store = incident_store
        self.analysis_store = analysis_store
        self._provider_factory = provider_factory
        self._provider: AnalysisProvider | None = None

    async def analyze(self, incident_id: str) -> IncidentAnalysisRead:
        return await asyncio.to_thread(self._analyze_sync, incident_id)

    async def latest(self, incident_id: str) -> IncidentAnalysisRead | None:
        return await asyncio.to_thread(self.analysis_store.latest, incident_id)

    def _analyze_sync(self, incident_id: str) -> IncidentAnalysisRead:
        incident = self.incident_store.get(incident_id)
        if incident is None:
            raise AnalysisIncidentNotFound
        try:
            provider = self._get_provider()
            result = provider.analyze(self._build_context(incident))
            result = self._redact_result(result)
            return self.analysis_store.save(
                incident_id=incident.id,
                provider=provider.name,
                model=provider.model,
                analysis=result,
            )
        except AIConfigurationError:
            raise
        except Exception as exc:
            logger.error(
                "Incident analysis failed for incident %s (%s)",
                incident.id,
                type(exc).__name__,
            )
            raise

    def _get_provider(self) -> AnalysisProvider:
        if self._provider is None:
            self._provider = self._provider_factory()
        return self._provider

    @staticmethod
    def _build_context(incident: IncidentRead) -> dict[str, object]:
        details = incident.details
        metrics = details.get("container_metrics", {})
        return {
            "incident_id": incident.id,
            "timestamp": incident.created_at.isoformat(),
            "container": {
                "id": incident.container_id,
                "name": incident.container_name,
                "metrics": metrics,
            },
            "incident_category": incident.category,
            "detected_severity": incident.severity,
            "summary": incident.summary,
            "sanitized_logs": [redact_sensitive_text(line) for line in incident.relevant_logs],
            "detector_evidence": details,
            "current_status": incident.status,
        }

    @staticmethod
    def _redact_result(result: RootCauseAnalysis) -> RootCauseAnalysis:
        fields = result.model_dump()
        for key, value in fields.items():
            if isinstance(value, str):
                fields[key] = redact_sensitive_text(value)
            elif isinstance(value, list):
                fields[key] = [redact_sensitive_text(item) for item in value]
        return RootCauseAnalysis.model_validate(fields)

    def close(self) -> None:
        if self._provider is not None:
            self._provider.close()
            self._provider = None
