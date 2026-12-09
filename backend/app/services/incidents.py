import hashlib
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import docker
from docker.errors import DockerException, NotFound
from sqlalchemy import Select, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.models.incident import Incident
from app.schemas.incidents import IncidentRead
from app.schemas.monitoring import ContainerMetrics, MonitoringSnapshot
from app.services.log_processing import sanitize_and_filter_logs

logger = logging.getLogger(__name__)


class IncidentStore:
    """Owns incident persistence and duplicate/correlation behavior."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def record_or_update(
        self,
        *,
        container: ContainerMetrics,
        category: str,
        severity: str,
        summary: str,
        logs: list[str],
        sampled_at: datetime,
        details: dict[str, object],
        correlation_window_seconds: int,
    ) -> None:
        fingerprint = hashlib.sha256(f"{container.id}:{category}".encode()).hexdigest()
        with self._session_factory() as session:
            existing = session.scalar(
                select(Incident)
                .where(Incident.fingerprint == fingerprint, Incident.status == "open")
                .order_by(Incident.created_at.desc())
                .limit(1)
            )
            if existing is not None:
                existing.last_seen = sampled_at
                existing.severity = severity
                existing.summary = summary
                existing.relevant_logs = logs
                existing.details = details
                session.commit()
                return

            correlation_cutoff = sampled_at - timedelta(seconds=correlation_window_seconds)
            correlated = session.scalar(
                select(Incident)
                .where(
                    Incident.container_id == container.id,
                    Incident.created_at >= correlation_cutoff,
                )
                .order_by(Incident.created_at.desc())
                .limit(1)
            )
            session.add(
                Incident(
                    id=str(uuid.uuid4()),
                    created_at=sampled_at,
                    last_seen=sampled_at,
                    container_id=container.id,
                    container_name=container.name,
                    category=category,
                    severity=severity,
                    summary=summary,
                    relevant_logs=logs,
                    status="open",
                    fingerprint=fingerprint,
                    correlation_id=correlated.correlation_id if correlated else str(uuid.uuid4()),
                    details=details,
                )
            )
            session.commit()

    def list(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        container_id: str | None = None,
        limit: int = 100,
    ) -> list[IncidentRead]:
        statement: Select[tuple[Incident]] = select(Incident)
        if status:
            statement = statement.where(Incident.status == status)
        if category:
            statement = statement.where(Incident.category == category)
        if container_id:
            statement = statement.where(Incident.container_id == container_id)
        statement = statement.order_by(Incident.created_at.desc()).limit(limit)
        with self._session_factory() as session:
            return [IncidentRead.model_validate(row) for row in session.scalars(statement).all()]

    def get(self, incident_id: str) -> IncidentRead | None:
        with self._session_factory() as session:
            row = session.get(Incident, incident_id)
            return IncidentRead.model_validate(row) if row else None

    def set_status(self, incident_id: str, status: str) -> None:
        with self._session_factory() as session:
            incident = session.get(Incident, incident_id)
            if incident is not None:
                incident.status = status
                session.commit()


class IncidentDetectionService:
    """Evaluates monitoring snapshots, collects sanitized logs, and stores incidents."""

    def __init__(
        self,
        store: IncidentStore,
        *,
        settings: Settings | None = None,
        docker_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.store = store
        self.settings = settings or get_settings()
        self._docker_client_factory = docker_client_factory or (lambda: docker.from_env(timeout=5))
        self._docker_client: Any | None = None
        self._restart_counts: dict[str, int] = {}
        self._threshold_streaks: dict[tuple[str, str], int] = defaultdict(int)

    async def process_snapshot(self, snapshot: MonitoringSnapshot) -> None:
        """Run synchronous Docker/DB work outside the event loop."""
        import asyncio

        await asyncio.to_thread(self.process_snapshot_sync, snapshot)

    def process_snapshot_sync(self, snapshot: MonitoringSnapshot) -> None:
        if not snapshot.docker_available:
            return
        for container in snapshot.containers:
            events = self._events_for(container)
            status = container.status.lower()
            if not events and status != "running":
                self._reset_threshold_streaks(container.id)
            if not events:
                continue
            logs = self._collect_logs(container.id)
            for category, severity, summary, details in events:
                try:
                    details_with_metrics = {
                        **details,
                        "container_metrics": {
                            "image": container.image,
                            "status": container.status,
                            "restart_count": container.restart_count,
                            "health_status": container.health_status,
                            "cpu_percent": container.cpu_percent,
                            "memory_percent": container.memory_percent,
                            "memory_usage_bytes": container.memory_usage_bytes,
                            "memory_limit_bytes": container.memory_limit_bytes,
                        },
                    }
                    self.store.record_or_update(
                        container=container,
                        category=category,
                        severity=severity,
                        summary=summary,
                        logs=logs,
                        sampled_at=snapshot.sampled_at,
                        details=details_with_metrics,
                        correlation_window_seconds=self.settings.incident_correlation_window_seconds,
                    )
                except Exception:
                    logger.exception(
                        "Could not persist %s incident for %s", category, container.id[:12]
                    )
            if status != "running":
                self._reset_threshold_streaks(container.id)

    def _events_for(
        self, container: ContainerMetrics
    ) -> list[tuple[str, str, str, dict[str, object]]]:
        events: list[tuple[str, str, str, dict[str, object]]] = []
        status = container.status.lower()
        if status in {"exited", "dead"}:
            events.append(
                (
                    "container_stopped",
                    "critical",
                    f"Container {container.name} is {status}",
                    {"container_status": status},
                )
            )
        if status == "running" and container.health_status.lower() == "unhealthy":
            events.append(
                (
                    "container_unhealthy",
                    "high",
                    f"Container {container.name} reports unhealthy",
                    {"health_status": container.health_status},
                )
            )

        previous_restart_count = self._restart_counts.get(container.id)
        if previous_restart_count is not None and container.restart_count > previous_restart_count:
            events.append(
                (
                    "container_restart",
                    "high",
                    f"Container {container.name} restarted unexpectedly",
                    {
                        "previous_restart_count": previous_restart_count,
                        "restart_count": container.restart_count,
                    },
                )
            )
        self._restart_counts[container.id] = container.restart_count

        if status == "running":
            events.extend(self._threshold_events(container))
        return events

    def _threshold_events(
        self, container: ContainerMetrics
    ) -> list[tuple[str, str, str, dict[str, object]]]:
        events = []
        thresholds = (
            ("cpu", container.cpu_percent, self.settings.cpu_threshold_percent),
            ("memory", container.memory_percent, self.settings.memory_threshold_percent),
        )
        for resource, value, threshold in thresholds:
            key = (container.id, resource)
            if value is None or value <= threshold:
                self._threshold_streaks[key] = 0
                continue
            self._threshold_streaks[key] += 1
            if self._threshold_streaks[key] >= self.settings.resource_threshold_consecutive_samples:
                category = f"{resource}_threshold"
                severity = "critical" if value >= 95 else "warning"
                events.append(
                    (
                        category,
                        severity,
                        f"Container {container.name} {resource} usage is {value:.1f}% (threshold {threshold:.1f}%)",
                        {
                            "value_percent": value,
                            "threshold_percent": threshold,
                            "consecutive_samples": self._threshold_streaks[key],
                        },
                    )
                )
        return events

    def _reset_threshold_streaks(self, container_id: str) -> None:
        for resource in ("cpu", "memory"):
            self._threshold_streaks[(container_id, resource)] = 0

    def _collect_logs(self, container_id: str) -> list[str]:
        try:
            if self._docker_client is None:
                self._docker_client = self._docker_client_factory()
            container = self._docker_client.containers.get(container_id)
            raw_logs = container.logs(
                tail=self.settings.incident_log_tail_lines,
                timestamps=True,
                stdout=True,
                stderr=True,
            )
            return sanitize_and_filter_logs(raw_logs)
        except (DockerException, NotFound, OSError) as exc:
            logger.info("Incident log collection unavailable (%s)", type(exc).__name__)
            return []
        except Exception:
            logger.exception("Unexpected incident log collection failure")
            return []

    def close(self) -> None:
        if self._docker_client is not None:
            self._docker_client.close()
            self._docker_client = None
