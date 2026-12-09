import asyncio
import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic, sleep
from typing import Any

import docker
from docker.errors import DockerException, NotFound
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models.incident import RecoveryAttempt
from app.schemas.incidents import RecoveryAttemptRead, RecoveryRequest
from app.services.incidents import IncidentStore

logger = logging.getLogger(__name__)
_CONTAINER_ID = re.compile(r"^[0-9a-fA-F]{64}$")
PERMITTED_OPERATIONS = frozenset({"restart"})


class RecoveryNotFound(Exception):
    pass


class RecoveryRejected(Exception):
    def __init__(self, message: str, *, attempt: RecoveryAttemptRead | None = None) -> None:
        super().__init__(message)
        self.attempt = attempt


class RecoveryStore:
    """Persists each operator recovery request and its outcome."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def create(
        self,
        *,
        incident_id: str,
        container_id: str,
        container_name: str,
        operation: str,
        initiated_by: str,
        before_status: str | None,
        outcome: str = "pending",
        message: str = "Restart request accepted for execution.",
    ) -> str:
        attempt_id = str(uuid.uuid4())
        with self._session_factory() as session:
            session.add(
                RecoveryAttempt(
                    id=attempt_id,
                    incident_id=incident_id,
                    container_id=container_id,
                    container_name=container_name,
                    operation=operation,
                    initiated_by=initiated_by,
                    requested_at=datetime.now(UTC),
                    completed_at=None if outcome == "pending" else datetime.now(UTC),
                    outcome=outcome,
                    before_status=before_status,
                    after_status=None,
                    verification=None,
                    message=message,
                )
            )
            session.commit()
        return attempt_id

    def finish(
        self,
        attempt_id: str,
        *,
        outcome: str,
        after_status: str | None,
        verification: str,
        message: str,
    ) -> RecoveryAttemptRead:
        with self._session_factory() as session:
            attempt = session.get(RecoveryAttempt, attempt_id)
            if attempt is None:
                raise RuntimeError("Recovery audit record disappeared")
            attempt.completed_at = datetime.now(UTC)
            attempt.outcome = outcome
            attempt.after_status = after_status
            attempt.verification = verification
            attempt.message = message[:500]
            session.commit()
            session.refresh(attempt)
            return RecoveryAttemptRead.model_validate(attempt)

    def list_for_incident(self, incident_id: str) -> list[RecoveryAttemptRead]:
        from sqlalchemy import select

        with self._session_factory() as session:
            attempts = session.scalars(
                select(RecoveryAttempt)
                .where(RecoveryAttempt.incident_id == incident_id)
                .order_by(RecoveryAttempt.requested_at.desc())
                .limit(100)
            ).all()
            return [RecoveryAttemptRead.model_validate(item) for item in attempts]


class RemediationService:
    """Performs allowlisted Docker restart operations and verifies resulting health."""

    def __init__(
        self,
        incident_store: IncidentStore,
        recovery_store: RecoveryStore,
        settings: Settings,
        *,
        docker_client_factory: Callable[[], Any] | None = None,
        wait: Callable[[float], None] = sleep,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.incident_store = incident_store
        self.recovery_store = recovery_store
        self.settings = settings
        self._docker_client_factory = docker_client_factory or (lambda: docker.from_env(timeout=5))
        self._docker_client: Any | None = None
        self._wait = wait
        self._clock = clock
        self._lock = asyncio.Lock()

    async def restart(
        self,
        incident_id: str,
        request: RecoveryRequest,
        *,
        initiated_by: str,
    ) -> RecoveryAttemptRead:
        async with self._lock:
            return await asyncio.to_thread(
                self._restart_sync,
                incident_id,
                request,
                initiated_by,
            )

    def _restart_sync(
        self,
        incident_id: str,
        request: RecoveryRequest,
        initiated_by: str,
    ) -> RecoveryAttemptRead:
        incident = self.incident_store.get(incident_id)
        if incident is None:
            raise RecoveryNotFound
        if request.operation not in PERMITTED_OPERATIONS:
            raise RecoveryRejected("Requested operation is not allowed")
        if not request.confirm:
            raise RecoveryRejected("Explicit confirmation is required")
        if not _CONTAINER_ID.fullmatch(request.container_id):
            raise RecoveryRejected("Container ID is invalid")
        if request.container_id.lower() != incident.container_id.lower():
            attempt_id = self.recovery_store.create(
                incident_id=incident.id,
                container_id=incident.container_id,
                container_name=incident.container_name,
                operation=request.operation,
                initiated_by=initiated_by,
                before_status=None,
                outcome="denied",
                message="Requested container ID did not match the incident target.",
            )
            denied = self.recovery_store.finish(
                attempt_id,
                outcome="denied",
                after_status=None,
                verification="not_run",
                message="Requested container ID did not match the incident target.",
            )
            raise RecoveryRejected(
                "Container ID does not match the incident target", attempt=denied
            )
        if incident.status != "open":
            attempt_id = self.recovery_store.create(
                incident_id=incident.id,
                container_id=incident.container_id,
                container_name=incident.container_name,
                operation=request.operation,
                initiated_by=initiated_by,
                before_status=None,
                outcome="denied",
                message="Only open incidents are eligible for recovery.",
            )
            denied = self.recovery_store.finish(
                attempt_id,
                outcome="denied",
                after_status=None,
                verification="not_run",
                message="Only open incidents are eligible for recovery.",
            )
            raise RecoveryRejected("Only open incidents can be recovered", attempt=denied)
        if incident.container_name not in self.settings.recovery_container_allowlist:
            attempt_id = self.recovery_store.create(
                incident_id=incident.id,
                container_id=incident.container_id,
                container_name=incident.container_name,
                operation=request.operation,
                initiated_by=initiated_by,
                before_status=None,
                outcome="denied",
                message="Target container is not in the recovery allowlist.",
            )
            denied = self.recovery_store.finish(
                attempt_id,
                outcome="denied",
                after_status=None,
                verification="not_run",
                message="Target container is not in the recovery allowlist.",
            )
            raise RecoveryRejected("Target container is not allowlisted", attempt=denied)

        try:
            container = self._get_client().containers.get(incident.container_id)
            container.reload()
        except (DockerException, NotFound, OSError) as exc:
            attempt_id = self.recovery_store.create(
                incident_id=incident.id,
                container_id=incident.container_id,
                container_name=incident.container_name,
                operation=request.operation,
                initiated_by=initiated_by,
                before_status=None,
                outcome="failed",
                message="Docker Engine could not validate the requested container.",
            )
            denied = self.recovery_store.finish(
                attempt_id,
                outcome="failed",
                after_status=None,
                verification="not_run",
                message="Docker Engine could not validate the requested container.",
            )
            logger.warning("Docker target validation failed (%s)", type(exc).__name__)
            raise RecoveryRejected(
                "Docker Engine could not validate the recovery target", attempt=denied
            ) from exc

        actual_id = str(container.attrs.get("Id") or container.id)
        actual_name = str(container.attrs.get("Name") or container.name).lstrip("/")
        if (
            actual_id.lower() != incident.container_id.lower()
            or actual_name != incident.container_name
        ):
            attempt_id = self.recovery_store.create(
                incident_id=incident.id,
                container_id=incident.container_id,
                container_name=incident.container_name,
                operation=request.operation,
                initiated_by=initiated_by,
                before_status=str(container.attrs.get("State", {}).get("Status") or "unknown"),
                outcome="denied",
                message="Docker target identity did not match the incident record.",
            )
            denied = self.recovery_store.finish(
                attempt_id,
                outcome="denied",
                after_status=str(container.attrs.get("State", {}).get("Status") or "unknown"),
                verification="not_run",
                message="Docker target identity did not match the incident record.",
            )
            raise RecoveryRejected(
                "Docker target identity changed; restart was not attempted", attempt=denied
            )

        before_status = str(container.attrs.get("State", {}).get("Status") or container.status)
        attempt_id = self.recovery_store.create(
            incident_id=incident.id,
            container_id=actual_id,
            container_name=actual_name,
            operation=request.operation,
            initiated_by=initiated_by,
            before_status=before_status,
        )
        try:
            # The only operation is Docker Engine's restart API; no shell or model command is run.
            container.restart(timeout=10)
            deadline = self._clock() + self.settings.recovery_health_timeout_seconds
            after_status = "unknown"
            verification = "pending"
            while self._clock() < deadline:
                container.reload()
                attrs = container.attrs
                state = attrs.get("State", {})
                after_status = str(state.get("Status") or container.status or "unknown")
                health = str((state.get("Health") or {}).get("Status") or "not_configured")
                if after_status == "running" and health in {"healthy", "not_configured"}:
                    verification = "healthy" if health == "healthy" else "running"
                    self.incident_store.set_status(incident.id, "resolved")
                    return self.recovery_store.finish(
                        attempt_id,
                        outcome="succeeded",
                        after_status=after_status,
                        verification=verification,
                        message="Container restart succeeded and post-recovery health was verified.",
                    )
                self._wait(self.settings.recovery_health_poll_seconds)
            return self.recovery_store.finish(
                attempt_id,
                outcome="failed",
                after_status=after_status,
                verification="timeout",
                message="Container did not become healthy before the verification timeout.",
            )
        except (DockerException, NotFound, OSError, TimeoutError) as exc:
            logger.warning("Docker restart or verification failed (%s)", type(exc).__name__)
            return self.recovery_store.finish(
                attempt_id,
                outcome="failed",
                after_status=None,
                verification="error",
                message="Docker restart or post-recovery verification failed.",
            )
        except Exception as exc:  # noqa: BLE001 - audit unexpected failures without leaking details
            logger.error("Unexpected recovery failure (%s)", type(exc).__name__)
            return self.recovery_store.finish(
                attempt_id,
                outcome="failed",
                after_status=None,
                verification="error",
                message="Recovery failed unexpectedly; inspect backend and container logs.",
            )

    def _get_client(self) -> Any:
        if self._docker_client is None:
            self._docker_client = self._docker_client_factory()
        return self._docker_client

    def close(self) -> None:
        if self._docker_client is not None:
            self._docker_client.close()
            self._docker_client = None
