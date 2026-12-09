import asyncio
import re

import docker
from docker.errors import DockerException, NotFound
from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.schemas.monitoring import ContainerMetrics, HostMetrics, MonitoringSnapshot
from app.security import SESSION_COOKIE_NAME, valid_dashboard_session
from app.services.log_processing import sanitize_and_filter_logs
from app.services.monitoring import MonitoringService

router = APIRouter()
_CONTAINER_ID = re.compile(r"^[0-9a-fA-F]{12,64}$")


def is_valid_container_id(container_id: str) -> bool:
    return bool(_CONTAINER_ID.fullmatch(container_id))


def fetch_sanitized_container_logs(container_id: str, tail: int) -> list[str]:
    client = docker.from_env(timeout=5)
    try:
        container = client.containers.get(container_id)
        raw = container.logs(tail=tail, timestamps=True)
        return sanitize_and_filter_logs(raw, max_lines=min(tail, 200), max_chars=24000)
    finally:
        client.close()


def get_service(request: Request) -> MonitoringService:
    return request.app.state.monitoring_service


@router.get("/api/v1/monitoring", response_model=MonitoringSnapshot, tags=["monitoring"])
async def monitoring_snapshot(request: Request) -> MonitoringSnapshot:
    return await get_service(request).get_snapshot()


@router.get(
    "/api/v1/monitoring/containers",
    response_model=list[ContainerMetrics],
    tags=["monitoring"],
)
async def monitored_containers(request: Request) -> list[ContainerMetrics]:
    snapshot = await get_service(request).get_snapshot()
    if not snapshot.docker_available:
        raise HTTPException(status_code=503, detail=snapshot.docker_error)
    return snapshot.containers


@router.get("/api/v1/monitoring/containers/{container_id}/logs", tags=["monitoring"])
async def container_logs(
    container_id: str,
    tail: int = Query(default=200, ge=1, le=2000),
) -> dict[str, object]:
    """Return filtered, sanitized logs fetched from Docker Engine."""
    if not is_valid_container_id(container_id):
        raise HTTPException(status_code=422, detail="Container ID is invalid")

    try:
        logs = await asyncio.to_thread(fetch_sanitized_container_logs, container_id, tail)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="Container not found") from exc
    except (DockerException, OSError) as exc:
        raise HTTPException(status_code=503, detail="Docker Engine is unavailable") from exc
    return {"container_id": container_id, "logs": logs}


@router.get("/api/v1/monitoring/host", response_model=HostMetrics, tags=["monitoring"])
async def host_metrics(request: Request) -> HostMetrics:
    snapshot = await get_service(request).get_snapshot()
    if snapshot.host is None:
        raise HTTPException(
            status_code=503, detail=snapshot.host_error or "Host metrics unavailable"
        )
    return snapshot.host


@router.websocket("/ws/monitoring")
async def monitoring_updates(websocket: WebSocket) -> None:
    settings = get_settings()
    if settings.dashboard_auth_required and not valid_dashboard_session(
        websocket.cookies.get(SESSION_COOKIE_NAME), settings
    ):
        await websocket.close(code=1008)
        return
    service: MonitoringService = websocket.app.state.monitoring_service
    queue = await service.subscribe()
    try:
        await websocket.accept()
        await websocket.send_json((await service.get_snapshot()).model_dump(mode="json"))
        while True:
            snapshot = await queue.get()
            await websocket.send_json(snapshot.model_dump(mode="json"))
    except WebSocketDisconnect:
        pass
    finally:
        await service.unsubscribe(queue)
