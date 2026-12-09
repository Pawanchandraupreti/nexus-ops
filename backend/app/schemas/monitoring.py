from datetime import datetime

from pydantic import BaseModel, Field


class HostMetrics(BaseModel):
    sampled_at: datetime
    cpu_percent: float = Field(ge=0)
    memory_total_bytes: int = Field(ge=0)
    memory_used_bytes: int = Field(ge=0)
    memory_available_bytes: int = Field(ge=0)
    memory_percent: float = Field(ge=0, le=100)
    disk_path: str
    disk_total_bytes: int = Field(ge=0)
    disk_used_bytes: int = Field(ge=0)
    disk_free_bytes: int = Field(ge=0)
    disk_percent: float = Field(ge=0, le=100)


class ContainerMetrics(BaseModel):
    id: str
    name: str
    image: str
    status: str
    restart_count: int = Field(ge=0)
    health_status: str
    cpu_percent: float | None = Field(default=None, ge=0)
    memory_usage_bytes: int | None = Field(default=None, ge=0)
    memory_limit_bytes: int | None = Field(default=None, ge=0)
    memory_percent: float | None = Field(default=None, ge=0, le=100)


class MonitoringSnapshot(BaseModel):
    sampled_at: datetime
    interval_seconds: float = Field(gt=0)
    docker_available: bool
    docker_error: str | None = None
    host: HostMetrics | None = None
    host_error: str | None = None
    containers: list[ContainerMetrics] = Field(default_factory=list)
