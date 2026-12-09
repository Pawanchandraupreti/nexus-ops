import asyncio
from types import SimpleNamespace

import docker
import pytest
from fastapi import HTTPException

from app.api.monitoring_routes import monitored_containers
from app.schemas.monitoring import MonitoringSnapshot
from app.services.monitoring import MonitoringService


class FakeContainer:
    def __init__(self, attrs: dict, stats: dict | None = None) -> None:
        self.attrs = attrs
        self.id = attrs["Id"]
        self.name = attrs["Name"].lstrip("/")
        self.status = attrs["State"]["Status"]
        self._stats = stats

    def reload(self) -> None:
        return None

    def stats(self, stream: bool = False) -> dict:
        assert stream is False
        if self._stats is None:
            raise AssertionError("stopped containers should not be queried for stats")
        return self._stats


class FakeDockerClient:
    def __init__(self, containers: list[FakeContainer]) -> None:
        self.containers = SimpleNamespace(list=lambda all: containers)

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        return None


def docker_stats() -> dict:
    return {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 600},
            "system_cpu_usage": 2000,
            "online_cpus": 2,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": 100},
            "system_cpu_usage": 1000,
        },
        "memory_stats": {
            "usage": 1200,
            "limit": 2000,
            "stats": {"inactive_file": 200},
        },
    }


def test_snapshot_includes_running_and_stopped_containers() -> None:
    running = FakeContainer(
        {
            "Id": "running-container-id",
            "Name": "/api-worker",
            "Config": {"Image": "example/api:1.0"},
            "State": {"Status": "running", "Health": {"Status": "healthy"}},
            "RestartCount": 2,
        },
        docker_stats(),
    )
    stopped = FakeContainer(
        {
            "Id": "stopped-container-id",
            "Name": "/old-worker",
            "Config": {"Image": "alpine:latest"},
            "State": {"Status": "exited"},
            "RestartCount": 1,
        }
    )
    service = MonitoringService(
        docker_client_factory=lambda: FakeDockerClient([running, stopped])  # type: ignore[arg-type]
    )

    snapshot = service._collect_snapshot()

    assert snapshot.docker_available is True
    assert snapshot.host is not None
    assert len(snapshot.containers) == 2
    active = next(item for item in snapshot.containers if item.name == "api-worker")
    assert active.id == "running-container-id"
    assert active.image == "example/api:1.0"
    assert active.status == "running"
    assert active.health_status == "healthy"
    assert active.restart_count == 2
    assert active.cpu_percent == 100.0
    assert active.memory_usage_bytes == 1000
    assert active.memory_limit_bytes == 2000
    assert active.memory_percent == 50.0

    inactive = next(item for item in snapshot.containers if item.name == "old-worker")
    assert inactive.status == "exited"
    assert inactive.health_status == "not_configured"
    assert inactive.cpu_percent is None
    assert inactive.memory_usage_bytes is None


def test_snapshot_handles_unavailable_docker_engine() -> None:
    def unavailable_client() -> docker.DockerClient:
        raise docker.errors.DockerException("connection refused")

    snapshot = MonitoringService(docker_client_factory=unavailable_client)._collect_snapshot()

    assert snapshot.docker_available is False
    assert (
        snapshot.docker_error == "Docker Engine is unavailable; check its status and socket access"
    )
    assert snapshot.containers == []
    assert snapshot.host is not None


def test_bad_stats_payload_does_not_hide_container_from_snapshot() -> None:
    class BadStatsContainer(FakeContainer):
        def stats(self, stream: bool = False) -> dict:
            raise ValueError("Docker stats returned invalid JSON")

    running = BadStatsContainer(
        {
            "Id": "running-with-invalid-stats",
            "Name": "/api-worker",
            "Config": {"Image": "example/api:1.0"},
            "State": {"Status": "running"},
            "RestartCount": 0,
        },
        docker_stats(),
    )
    service = MonitoringService(
        docker_client_factory=lambda: FakeDockerClient([running])  # type: ignore[arg-type]
    )

    snapshot = service._collect_snapshot()

    assert snapshot.docker_available is True
    assert len(snapshot.containers) == 1
    assert snapshot.containers[0].status == "running"
    assert snapshot.containers[0].cpu_percent is None


def test_cpu_and_memory_metric_helpers_handle_missing_samples() -> None:
    assert MonitoringService._cpu_percent({}) is None
    assert MonitoringService._memory_metrics({}) == (None, None, None)


def test_container_endpoint_returns_503_when_docker_is_unavailable() -> None:
    service = MonitoringService(docker_client_factory=lambda: FakeDockerClient([]))  # type: ignore[arg-type]
    service._snapshot = MonitoringSnapshot(
        sampled_at=service._snapshot.sampled_at,
        interval_seconds=5,
        docker_available=False,
        docker_error="Docker Engine is unavailable",
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(monitoring_service=service))
    )

    async def call_endpoint() -> None:
        with pytest.raises(HTTPException) as error:
            await monitored_containers(request)  # type: ignore[arg-type]
        assert error.value.status_code == 503

    asyncio.run(call_endpoint())


def test_subscribers_receive_latest_snapshot_without_backlog() -> None:
    service = MonitoringService(docker_client_factory=lambda: FakeDockerClient([]))  # type: ignore[arg-type]

    async def check_subscriber() -> None:
        queue = await service.subscribe()
        first = service._snapshot.model_copy()
        latest = first.model_copy(update={"docker_available": True, "docker_error": None})

        await service._publish(first)
        await service._publish(latest)

        assert await queue.get() is latest
        await service.unsubscribe(queue)

    asyncio.run(check_subscriber())
