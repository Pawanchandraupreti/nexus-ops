from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    app_name: str = "AIOps Incident Analyzer API"
    database_url: str = (
        "postgresql+psycopg://aiops:change_me_for_local_development@localhost:5432/aiops"
    )
    cors_origins: str = "http://localhost:5173"
    monitoring_interval_seconds: float = Field(default=5.0, gt=0, le=300)
    cpu_threshold_percent: float = Field(default=85.0, ge=0, le=100)
    memory_threshold_percent: float = Field(default=85.0, ge=0, le=100)
    resource_threshold_consecutive_samples: int = Field(default=2, ge=1, le=20)
    incident_log_tail_lines: int = Field(default=200, ge=1, le=2000)
    incident_correlation_window_seconds: int = Field(default=300, ge=1, le=86400)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.6-flash"
    ai_analysis_max_retries: int = Field(default=2, ge=1, le=3)
    ai_analysis_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    aiops_operator_token: SecretStr | None = Field(default=None, min_length=32)
    recovery_operator_name: str = Field(default="local-operator", min_length=1, max_length=128)
    recovery_allowed_container_names: str = ""
    recovery_health_timeout_seconds: int = Field(default=45, ge=5, le=300)
    recovery_health_poll_seconds: float = Field(default=1.0, ge=0.2, le=10)
    dashboard_auth_required: bool = False

    model_config = SettingsConfigDict(env_file=ROOT_ENV, env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def recovery_container_allowlist(self) -> set[str]:
        return {
            name.strip()
            for name in self.recovery_allowed_container_names.split(",")
            if name.strip()
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
