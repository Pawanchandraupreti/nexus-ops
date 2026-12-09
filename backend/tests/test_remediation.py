from datetime import UTC, datetime
from types import SimpleNamespace

import docker
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import SecretStr, ValidationError

from app.api.recovery_routes import authenticated_operator
from app.api.recovery_routes import router as recovery_router
from app.core.config import Settings
from app.schemas.incidents import RecoveryRequest
from app.services.remediation import RecoveryRejected, RecoveryStore, RemediationService
from tests.test_incidents import container, make_detector, snapshot

CONTAINER_ID = "a" * 64


class FakeRecoveryContainer:
    def __init__(self, *, start_healthy: bool = False, restart_error: Exception | None = None):
        initial_status = "running" if start_healthy else "exited"
        self.id = CONTAINER_ID
        self.name = "recovery-test"
        self.status = initial_status
        self.attrs = {
            "Id": CONTAINER_ID,
            "Name": "/recovery-test",
            "State": {"Status": initial_status, "Health": {"Status": "healthy"}},
        }
        self.restart_error = restart_error
        self.restart_calls = 0

    def reload(self) -> None:
        return None

    def restart(self, timeout: int) -> None:
        assert timeout == 10
        self.restart_calls += 1
        if self.restart_error:
            raise self.restart_error
        self.status = "running"
        self.attrs["State"]["Status"] = self.status


class FakeRecoveryClient:
    def __init__(self, container: FakeRecoveryContainer):
        self.container = container
        self.containers = SimpleNamespace(get=self.get)

    def get(self, container_id: str) -> FakeRecoveryContainer:
        assert container_id == CONTAINER_ID
        return self.container

    def close(self) -> None:
        pass


def setup_recovery(*, allowed: bool = True, fake_container: FakeRecoveryContainer | None = None):
    engine, incident_store, detector = make_detector()
    stopped = container(id=CONTAINER_ID, name="recovery-test", status="exited")
    detector.process_snapshot_sync(snapshot(stopped, timestamp=datetime.now(UTC)))
    incident = incident_store.list(container_id=CONTAINER_ID)[0]
    recovery_store = RecoveryStore(incident_store._session_factory)
    settings = Settings(
        database_url="sqlite://",
        aiops_operator_token=SecretStr("t" * 48),
        recovery_operator_name="stage5-operator",
        recovery_allowed_container_names="recovery-test" if allowed else "other-test",
        recovery_health_timeout_seconds=5,
        recovery_health_poll_seconds=1,
    )
    target = fake_container or FakeRecoveryContainer()
    service = RemediationService(
        incident_store,
        recovery_store,
        settings,
        docker_client_factory=lambda: FakeRecoveryClient(target),
        wait=lambda _: None,
    )
    request = RecoveryRequest(operation="restart", container_id=CONTAINER_ID, confirm=True)
    return (
        engine,
        detector,
        incident_store,
        recovery_store,
        service,
        incident,
        request,
        target,
        settings,
    )


def test_operator_authentication_requires_configured_bearer_token() -> None:
    settings = Settings(
        aiops_operator_token=SecretStr("operator-token-" + "x" * 40),
        recovery_operator_name="test-operator",
    )
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials="operator-token-" + "x" * 40
    )
    assert authenticated_operator(credentials, settings) == "test-operator"

    with pytest.raises(HTTPException) as invalid:
        authenticated_operator(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong"), settings
        )
    assert invalid.value.status_code == 401

    with pytest.raises(HTTPException) as unconfigured:
        authenticated_operator(None, Settings(aiops_operator_token=None))
    assert unconfigured.value.status_code == 503


def test_every_recovery_endpoint_requires_operator_authentication() -> None:
    assert len(recovery_router.routes) == 2
    for route in recovery_router.routes:
        assert any(
            dependency.call is authenticated_operator for dependency in route.dependant.dependencies
        )


def test_recovery_request_requires_full_container_id_and_confirmation() -> None:
    with pytest.raises(ValidationError):
        RecoveryRequest(operation="restart", container_id="short-id", confirm=True)
    with pytest.raises(ValidationError):
        RecoveryRequest(operation="restart", container_id=CONTAINER_ID, confirm=False)
    with pytest.raises(ValidationError):
        RecoveryRequest(operation="delete", container_id=CONTAINER_ID, confirm=True)


def test_allowlisted_restart_is_verified_and_audited() -> None:
    (
        engine,
        detector,
        incident_store,
        recovery_store,
        service,
        incident,
        request,
        target,
        _,
    ) = setup_recovery()

    result = service._restart_sync(incident.id, request, initiated_by="stage5-operator")

    assert result.outcome == "succeeded"
    assert result.operation == "restart"
    assert result.initiated_by == "stage5-operator"
    assert result.before_status == "exited"
    assert result.after_status == "running"
    assert result.verification == "healthy"
    assert target.restart_calls == 1
    assert incident_store.get(incident.id).status == "resolved"
    stored = recovery_store.list_for_incident(incident.id)
    assert len(stored) == 1 and stored[0].id == result.id
    service.close()
    detector.close()
    engine.dispose()


def test_not_allowlisted_target_is_denied_and_audited_without_docker_access() -> None:
    (
        engine,
        detector,
        _,
        recovery_store,
        service,
        incident,
        request,
        target,
        _,
    ) = setup_recovery(allowed=False)

    with pytest.raises(RecoveryRejected) as rejected:
        service._restart_sync(incident.id, request, initiated_by="stage5-operator")

    assert rejected.value.attempt is not None
    assert rejected.value.attempt.outcome == "denied"
    assert target.restart_calls == 0
    assert len(recovery_store.list_for_incident(incident.id)) == 1
    service.close()
    detector.close()
    engine.dispose()


def test_docker_restart_error_is_recorded_and_incident_remains_open() -> None:
    target = FakeRecoveryContainer(
        restart_error=docker.errors.DockerException("engine unavailable")
    )
    (
        engine,
        detector,
        incident_store,
        recovery_store,
        service,
        incident,
        request,
        _,
        _,
    ) = setup_recovery(fake_container=target)

    result = service._restart_sync(incident.id, request, initiated_by="stage5-operator")

    assert result.outcome == "failed"
    assert result.verification == "error"
    assert result.completed_at is not None
    assert incident_store.get(incident.id).status == "open"
    assert recovery_store.list_for_incident(incident.id)[0].initiated_by == "stage5-operator"
    service.close()
    detector.close()
    engine.dispose()


def test_container_that_never_recovers_times_out_and_is_audited() -> None:
    now = [0.0]
    target = FakeRecoveryContainer()
    # Keep status exited after restart to exercise the verification deadline.
    original_restart = target.restart

    def restart(timeout: int) -> None:
        original_restart(timeout)
        target.status = "exited"
        target.attrs["State"]["Status"] = "exited"

    target.restart = restart
    (
        engine,
        detector,
        incident_store,
        recovery_store,
        service,
        incident,
        request,
        _,
        _,
    ) = setup_recovery(fake_container=target)
    service._clock = lambda: now[0]
    service._wait = lambda seconds: now.__setitem__(0, now[0] + seconds)

    result = service._restart_sync(incident.id, request, initiated_by="stage5-operator")

    assert result.outcome == "failed"
    assert result.verification == "timeout"
    assert result.after_status == "exited"
    assert incident_store.get(incident.id).status == "open"
    assert recovery_store.list_for_incident(incident.id)
    service.close()
    detector.close()
    engine.dispose()
