from typing import Protocol

from app.schemas.incidents import RootCauseAnalysis


class AnalysisProvider(Protocol):
    name: str
    model: str

    def analyze(self, incident_context: dict[str, object]) -> RootCauseAnalysis: ...

    def close(self) -> None: ...


class AIConfigurationError(Exception):
    """Raised when the selected provider has not been configured."""


class AIProviderError(Exception):
    """Raised when the provider cannot return a valid structured response."""


class AIResponseError(AIProviderError):
    """Raised when the provider response is empty or fails schema validation."""
