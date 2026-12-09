from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

IncidentCategory = Literal[
    "container_stopped",
    "container_unhealthy",
    "container_restart",
    "cpu_threshold",
    "memory_threshold",
]


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    created_at: datetime
    last_seen: datetime
    container_id: str
    container_name: str
    category: str
    severity: str
    summary: str
    relevant_logs: list[str]
    status: str
    correlation_id: str
    details: dict[str, object] = Field(default_factory=dict)


class RootCauseAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_category: IncidentCategory
    severity: Literal["critical", "high", "medium", "low", "unknown"]
    probable_root_cause: str = Field(min_length=1, max_length=2000)
    explanation: str = Field(min_length=1, max_length=4000)
    supporting_evidence: list[str] = Field(max_length=30)
    confidence: float = Field(ge=0, le=1)
    recommended_actions: list[str] = Field(max_length=20)
    suggested_commands: list[str] = Field(max_length=20)
    uncertainty: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def avoid_claims_without_evidence(self) -> "RootCauseAnalysis":
        self.supporting_evidence = [
            evidence.strip() for evidence in self.supporting_evidence if evidence.strip()
        ]
        if not self.supporting_evidence:
            self.probable_root_cause = "Insufficient evidence to determine a probable root cause."
            self.explanation = "The incident record contains no diagnostic evidence that supports a specific cause."
            self.confidence = 0.0
            self.uncertainty = "No supporting logs or metrics were available for this analysis."
            self.recommended_actions = [
                "Collect application logs and relevant metrics, then run the analysis again."
            ]
            self.suggested_commands = []
        return self


class IncidentAnalysisRead(RootCauseAnalysis):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    incident_id: str
    created_at: datetime
    provider: str
    model: str


class RecoveryRequest(BaseModel):
    operation: Literal["restart"]
    container_id: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    confirm: Literal[True]


class RecoveryAttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    incident_id: str
    container_id: str
    container_name: str
    operation: str
    initiated_by: str
    requested_at: datetime
    completed_at: datetime | None
    outcome: str
    before_status: str | None
    after_status: str | None
    verification: str | None
    message: str
