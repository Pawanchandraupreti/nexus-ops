from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.db.base import Base
from app.models.incident import Incident
from app.schemas.monitoring import ContainerMetrics, MonitoringSnapshot
from app.services.incidents import IncidentDetectionService, IncidentStore
from app.services.log_processing import sanitize_and_filter_logs


class FakeDockerClient:
    def __init__(self, raw_logs: bytes = b"ERROR request failed\n") -> None:
        self.containers = SimpleNamespace(
            get=lambda container_id: SimpleNamespace(logs=lambda **kwargs: raw_logs)
        )

    def close(self) -> None:
        pass


def make_detector(raw_logs: bytes = b"ERROR request failed\n"):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    store = IncidentStore(sessions)
    settings = Settings(
        database_url="sqlite://",
        cpu_threshold_percent=80,
        memory_threshold_percent=80,
        resource_threshold_consecutive_samples=2,
    )
    detector = IncidentDetectionService(
        store,
        settings=settings,
        docker_client_factory=lambda: FakeDockerClient(raw_logs),
    )
    return engine, store, detector


def container(**updates) -> ContainerMetrics:
    values = {
        "id": "abc123",
        "name": "api-test",
        "image": "example/api:latest",
        "status": "exited",
        "restart_count": 0,
        "health_status": "not_configured",
        "cpu_percent": None,
        "memory_usage_bytes": None,
        "memory_limit_bytes": None,
        "memory_percent": None,
    }
    values.update(updates)
    return ContainerMetrics(**values)


def snapshot(
    *containers: ContainerMetrics, timestamp: datetime | None = None
) -> MonitoringSnapshot:
    return MonitoringSnapshot(
        sampled_at=timestamp or datetime.now(UTC),
        interval_seconds=5,
        docker_available=True,
        containers=list(containers),
    )


def test_stopped_container_creates_sanitized_persisted_incident_and_deduplicates() -> None:
    engine, store, detector = make_detector(
        b"INFO GET /health 200\nERROR password=hunter2 connection refused\n"
    )
    item = container()
    detector.process_snapshot_sync(snapshot(item))
    detector.process_snapshot_sync(
        snapshot(item, timestamp=datetime.now(UTC) + timedelta(seconds=5))
    )

    incidents = store.list()
    assert len(incidents) == 1
    assert incidents[0].category == "container_stopped"
    assert incidents[0].status == "open"
    assert incidents[0].relevant_logs == ["ERROR password=[REDACTED] connection refused"]
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(Incident)) == 1
    detector.close()
    engine.dispose()


def test_unhealthy_restart_and_correlation() -> None:
    engine, store, detector = make_detector()
    t0 = datetime.now(UTC)
    healthy = container(status="running", health_status="healthy", restart_count=1)
    detector.process_snapshot_sync(snapshot(healthy, timestamp=t0))  # establish restart baseline
    unhealthy = container(status="running", health_status="unhealthy", restart_count=2)
    detector.process_snapshot_sync(snapshot(unhealthy, timestamp=t0 + timedelta(seconds=5)))
    incidents = store.list()
    assert {item.category for item in incidents} == {"container_unhealthy", "container_restart"}
    assert len({item.correlation_id for item in incidents}) == 1
    detector.close()
    engine.dispose()


def test_resource_incident_requires_configured_consecutive_samples() -> None:
    engine, store, detector = make_detector()
    busy = container(status="running", health_status="healthy", cpu_percent=95, memory_percent=20)
    detector.process_snapshot_sync(snapshot(busy))
    assert store.list() == []
    detector.process_snapshot_sync(
        snapshot(busy, timestamp=datetime.now(UTC) + timedelta(seconds=5))
    )
    incidents = store.list()
    assert len(incidents) == 1
    assert incidents[0].category == "cpu_threshold"
    assert incidents[0].severity == "critical"
    detector.close()
    engine.dispose()


def test_log_processing_masks_tokens_and_discards_health_noise() -> None:
    logs = (
        "GET /health 200\n"
        "INFO request accepted\n"
        "Traceback (most recent call last):\n"
        '  File "app.py", line 8, in run\n'
        "RuntimeError: GOOGLE_API_KEY=top-secret Authorization: Bearer abc.def\n"
    )
    result = sanitize_and_filter_logs(logs)
    joined = "\n".join(result)
    assert "GET /health" not in joined
    assert "Traceback" in joined
    assert "app.py" in joined
    assert "top-secret" not in joined
    assert "abc.def" not in joined


def test_log_processing_masks_quoted_secrets_and_private_key_blocks() -> None:
    logs = (
        'ERROR authentication failed password="two words" AWS_SECRET_ACCESS_KEY=long-lived-secret\n'
        "-----BEGIN PRIVATE KEY-----\n"
        "sensitive-key-material\n"
        "-----END PRIVATE KEY-----\n"
    )
    result = sanitize_and_filter_logs(logs)
    joined = "\n".join(result)
    assert "two words" not in joined
    assert "long-lived-secret" not in joined
    assert "sensitive-key-material" not in joined


def test_log_processing_masks_bare_provider_api_keys() -> None:
    logs = "ERROR request failed key=AIzaSyA123456789012345678901234567890123 and sk-123456789012345678901234"
    joined = "\n".join(sanitize_and_filter_logs(logs))
    assert "AIzaSyA123456789012345678901234567890123" not in joined
    assert "sk-123456789012345678901234" not in joined
