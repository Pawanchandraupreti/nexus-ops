import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import docker
import psutil
from docker.errors import DockerException, NotFound

from app.schemas.monitoring import ContainerMetrics, HostMetrics, MonitoringSnapshot

logger = logging.getLogger(__name__)


class MonitoringService:
    """Collects Docker and host metrics outside the request path and publishes snapshots."""

    def __init__(
        self,
        interval_seconds: float = 5.0,
        docker_client_factory: Callable[[], docker.DockerClient] | None = None,
        on_snapshot: Callable[[MonitoringSnapshot], Awaitable[None]] | None = None,
    ) -> None:
        self.interval_seconds = interval_seconds
        self._on_snapshot = on_snapshot
        self._docker_client_factory = docker_client_factory or (lambda: docker.from_env(timeout=5))
        self._docker_client: docker.DockerClient | None = None
        self._snapshot = MonitoringSnapshot(
            sampled_at=datetime.now(UTC),
            interval_seconds=interval_seconds,
            docker_available=False,
            docker_error="Initial monitoring sample is not ready",
        )
        self._snapshot_lock = asyncio.Lock()
        self._subscribers_lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue[MonitoringSnapshot]] = set()
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        # Prime psutil's non-blocking CPU counter; the first value is not meaningful.
        psutil.cpu_percent(interval=None)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="infrastructure-monitor")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            await self._task
            self._task = None
        if self._docker_client is not None:
            await asyncio.to_thread(self._docker_client.close)
            self._docker_client = None

    async def get_snapshot(self) -> MonitoringSnapshot:
        async with self._snapshot_lock:
            return self._snapshot

    async def subscribe(self) -> asyncio.Queue[MonitoringSnapshot]:
        queue: asyncio.Queue[MonitoringSnapshot] = asyncio.Queue(maxsize=1)
        async with self._subscribers_lock:
            self._subscribers.add(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[MonitoringSnapshot]) -> None:
        async with self._subscribers_lock:
            self._subscribers.discard(queue)

    async def _run(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            sample_started = time.monotonic()
            try:
                snapshot = await asyncio.to_thread(self._collect_snapshot)
            except Exception:
                logger.exception("Unexpected monitoring collection failure")
                snapshot = MonitoringSnapshot(
                    sampled_at=datetime.now(UTC),
                    interval_seconds=self.interval_seconds,
                    docker_available=False,
                    docker_error="Monitoring collection failed",
                )
            await self._publish(snapshot)
            if self._on_snapshot is not None:
                try:
                    await self._on_snapshot(snapshot)
                except Exception:
                    logger.exception("Snapshot incident processing failed")

            delay = max(0.0, self.interval_seconds - (time.monotonic() - sample_started))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def _publish(self, snapshot: MonitoringSnapshot) -> None:
        async with self._snapshot_lock:
            self._snapshot = snapshot
        async with self._subscribers_lock:
            for queue in tuple(self._subscribers):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                queue.put_nowait(snapshot)

    def _collect_snapshot(self) -> MonitoringSnapshot:
        sampled_at = datetime.now(UTC)
        host, host_error = self._collect_host_metrics(sampled_at)
        try:
            client = self._get_docker_client()
            client.ping()
            containers = self._collect_containers(client)
        except DockerException as exc:
            logger.warning("Docker monitoring unavailable (%s)", type(exc).__name__)
            return MonitoringSnapshot(
                sampled_at=sampled_at,
                interval_seconds=self.interval_seconds,
                docker_available=False,
                docker_error="Docker Engine is unavailable; check its status and socket access",
                host=host,
                host_error=host_error,
            )
        except Exception:
            logger.exception("Unexpected Docker monitoring failure")
            return MonitoringSnapshot(
                sampled_at=sampled_at,
                interval_seconds=self.interval_seconds,
                docker_available=False,
                docker_error="Docker monitoring failed",
                host=host,
                host_error=host_error,
            )

        return MonitoringSnapshot(
            sampled_at=sampled_at,
            interval_seconds=self.interval_seconds,
            docker_available=True,
            host=host,
            host_error=host_error,
            containers=containers,
        )

    def _get_docker_client(self) -> docker.DockerClient:
        if self._docker_client is None:
            self._docker_client = self._docker_client_factory()
        return self._docker_client

    @staticmethod
    def _collect_host_metrics(sampled_at: datetime) -> tuple[HostMetrics | None, str | None]:
        try:
            cpu_percent = psutil.cpu_percent(interval=None)
            memory = psutil.virtual_memory()
            disk_path = os.environ.get("HOST_DISK_PATH", os.path.abspath(os.sep))
            disk = psutil.disk_usage(disk_path)
        except (OSError, psutil.Error) as exc:
            logger.warning("Host metrics unavailable (%s)", type(exc).__name__)
            return None, "Host CPU, memory, or disk metrics are unavailable"

        return (
            HostMetrics(
                sampled_at=sampled_at,
                cpu_percent=round(cpu_percent, 2),
                memory_total_bytes=memory.total,
                memory_used_bytes=memory.used,
                memory_available_bytes=memory.available,
                memory_percent=round(memory.percent, 2),
                disk_path=disk_path,
                disk_total_bytes=disk.total,
                disk_used_bytes=disk.used,
                disk_free_bytes=disk.free,
                disk_percent=round(disk.percent, 2),
            ),
            None,
        )

    def _collect_containers(self, client: docker.DockerClient) -> list[ContainerMetrics]:
        containers: list[ContainerMetrics] = []
        for container in client.containers.list(all=True):
            try:
                container.reload()
                attrs: dict[str, Any] = container.attrs
                state = attrs.get("State") or {}
                status = str(state.get("Status") or container.status or "unknown")
                health = state.get("Health") or {}
                cpu_percent: float | None = None
                memory_usage: int | None = None
                memory_limit: int | None = None
                memory_percent: float | None = None
                if status == "running":
                    try:
                        stats = container.stats(stream=False)
                        cpu_percent = self._cpu_percent(stats)
                        memory_usage, memory_limit, memory_percent = self._memory_metrics(stats)
                    except (
                        DockerException,
                        AttributeError,
                        KeyError,
                        TypeError,
                        ValueError,
                    ) as exc:
                        # Docker Desktop proxies and daemon versions can return malformed
                        # stats payloads for individual containers. Keep discovery and
                        # incident detection available even when one metric sample fails.
                        logger.warning(
                            "Metrics unavailable for container %s (%s)",
                            attrs.get("Id", container.id)[:12],
                            type(exc).__name__,
                        )

                containers.append(
                    ContainerMetrics(
                        id=str(attrs.get("Id") or container.id),
                        name=str(attrs.get("Name") or container.name or "").lstrip("/"),
                        image=str((attrs.get("Config") or {}).get("Image") or "unknown"),
                        status=status,
                        restart_count=max(0, int(attrs.get("RestartCount") or 0)),
                        health_status=str(health.get("Status") or "not_configured"),
                        cpu_percent=cpu_percent,
                        memory_usage_bytes=memory_usage,
                        memory_limit_bytes=memory_limit,
                        memory_percent=memory_percent,
                    )
                )
            except NotFound:
                # A container can be removed between the list and inspect calls.
                continue
            except DockerException as exc:
                logger.debug("Container inspect failed (%s)", type(exc).__name__)
        return containers

    @staticmethod
    def _cpu_percent(stats: dict[str, Any]) -> float | None:
        cpu = stats.get("cpu_stats") or {}
        previous = stats.get("precpu_stats") or {}
        usage = cpu.get("cpu_usage") or {}
        previous_usage = previous.get("cpu_usage") or {}
        cpu_delta = int(usage.get("total_usage") or 0) - int(previous_usage.get("total_usage") or 0)
        system_delta = int(cpu.get("system_cpu_usage") or 0) - int(
            previous.get("system_cpu_usage") or 0
        )
        online_cpus = int(cpu.get("online_cpus") or len(usage.get("percpu_usage") or []) or 1)
        if cpu_delta < 0 or system_delta <= 0:
            return None
        return round((cpu_delta / system_delta) * online_cpus * 100.0, 2)

    @staticmethod
    def _memory_metrics(stats: dict[str, Any]) -> tuple[int | None, int | None, float | None]:
        memory = stats.get("memory_stats") or {}
        raw_usage = memory.get("usage")
        limit = memory.get("limit")
        if raw_usage is None or limit is None:
            return None, int(limit) if limit is not None else None, None
        memory_stats = memory.get("stats") or {}
        # Exclude reclaimable page cache where Docker reports it (cgroup v1/v2).
        cache = int(memory_stats.get("inactive_file") or memory_stats.get("cache") or 0)
        usage = max(0, int(raw_usage) - cache)
        limit = int(limit)
        percent = round((usage / limit) * 100.0, 2) if limit > 0 else None
        return usage, limit, percent
