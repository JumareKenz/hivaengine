"""Service health and control schemas."""

from typing import Optional
from pydantic import BaseModel, Field


class ServiceStatus(BaseModel):
    name: str
    display_name: str
    port: int
    systemd_unit: str
    systemd_state: str
    systemd_sub_state: str
    http_healthy: bool
    http_status_code: Optional[int] = None
    memory_mb: Optional[float] = None
    cpu_percent: Optional[float] = None
    uptime_seconds: Optional[int] = None
    error: Optional[str] = None


class ServicesOverview(BaseModel):
    services: list[ServiceStatus]
    all_healthy: bool
    healthy_count: int
    total_count: int


class RestartRequest(BaseModel):
    confirm: bool = Field(default=False, description="Must be true to execute restart")
    reason: Optional[str] = None


class RestartResponse(BaseModel):
    service: str
    restarted: bool
    message: str


class NginxLogsResponse(BaseModel):
    lines: list[str]
    log_path: str
    line_count: int
