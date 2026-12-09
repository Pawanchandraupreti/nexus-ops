from datetime import date

from pydantic import BaseModel, ConfigDict


class IncidentFrequency(BaseModel):
    day: date
    count: int


class CategoryFrequency(BaseModel):
    category: str
    count: int


class AnalyticsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_days: int
    incident_count: int
    open_incidents: int
    resolved_incidents: int
    incident_frequency: list[IncidentFrequency]
    category_frequency: list[CategoryFrequency]
    recovery_attempts: int
    successful_recoveries: int
    failed_recoveries: int
    recovery_success_rate: float | None
    mean_time_to_recovery_minutes: float | None
