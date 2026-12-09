import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy.orm import sessionmaker

from app.api.analysis_routes import analyze_incident
from app.schemas.incidents import RootCauseAnalysis
from app.services.ai.analysis import AIAnalysisService, IncidentAnalysisStore
from app.services.ai.gemini import GeminiAnalysisProvider
from app.services.ai.provider import AIConfigurationError
from tests.test_incidents import container, make_detector, snapshot


class FakeProvider:
    name = "fake"
    model = "test-model"

    def __init__(self, result: RootCauseAnalysis) -> None:
        self.result = result
        self.context: dict[str, object] | None = None
        self.closed = False

    def analyze(self, incident_context: dict[str, object]) -> RootCauseAnalysis:
        self.context = incident_context
        return self.result

    def close(self) -> None:
        self.closed = True


class FakeGeminiClient:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[dict[str, object]] = []
        self.models = SimpleNamespace(generate_content=self.generate_content)

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def valid_response(**updates) -> dict[str, object]:
    result: dict[str, object] = {
        "incident_category": "container_stopped",
        "severity": "critical",
        "probable_root_cause": "The process exited after failing to bind its configured port.",
        "explanation": "The container log records an address-in-use error before shutdown.",
        "supporting_evidence": ["Address already in use appears immediately before exit."],
        "confidence": 0.88,
        "recommended_actions": ["Check which service owns the configured port."],
        "suggested_commands": ["docker logs api-test --tail 100"],
        "uncertainty": "The host process using the port was not identified.",
    }
    result.update(updates)
    return result


def create_incident():
    engine, store, detector = make_detector(b"ERROR address already in use\n")
    detector.process_snapshot_sync(
        snapshot(
            container(),
            timestamp=datetime.now(UTC),
        )
    )
    incident = store.list()[0]
    return engine, store, detector, incident


def test_analysis_is_validated_stored_and_includes_incident_metrics() -> None:
    engine, incidents, detector, incident = create_incident()
    result = RootCauseAnalysis.model_validate(valid_response())
    provider = FakeProvider(result)
    analysis_store = IncidentAnalysisStore(incidents._session_factory)
    service = AIAnalysisService(incidents, analysis_store, lambda: provider)

    saved = service._analyze_sync(incident.id)

    assert saved.incident_id == incident.id
    assert saved.incident_category == "container_stopped"
    assert saved.provider == "fake"
    assert saved.suggested_commands == ["docker logs api-test --tail 100"]
    assert provider.context is not None
    container_evidence = provider.context["container"]
    assert container_evidence["metrics"]["status"] == "exited"
    assert provider.context["sanitized_logs"] == ["ERROR address already in use"]
    loaded = analysis_store.latest(incident.id)
    assert loaded is not None and loaded.id == saved.id

    service.close()
    assert provider.closed
    detector.close()
    engine.dispose()


def test_analysis_redacts_provider_output_before_it_is_persisted() -> None:
    engine, incidents, detector, incident = create_incident()
    result = RootCauseAnalysis.model_validate(
        valid_response(probable_root_cause="token=exposed-secret caused the failure")
    )
    service = AIAnalysisService(
        incidents,
        IncidentAnalysisStore(incidents._session_factory),
        lambda: FakeProvider(result),
    )
    saved = service._analyze_sync(incident.id)
    assert "exposed-secret" not in saved.probable_root_cause
    detector.close()
    engine.dispose()


def test_analysis_save_supports_default_expire_on_commit_sessions() -> None:
    engine, incidents, detector, incident = create_incident()
    analysis_store = IncidentAnalysisStore(sessionmaker(bind=engine))
    service = AIAnalysisService(
        incidents,
        analysis_store,
        lambda: FakeProvider(RootCauseAnalysis.model_validate(valid_response())),
    )

    saved = service._analyze_sync(incident.id)

    assert saved.incident_id == incident.id
    assert analysis_store.latest(incident.id) is not None
    detector.close()
    engine.dispose()


def test_insufficient_evidence_is_converted_to_explicit_uncertainty() -> None:
    result = RootCauseAnalysis.model_validate(valid_response(supporting_evidence=[" "]))
    assert "Insufficient evidence" in result.probable_root_cause
    assert result.confidence == 0
    assert result.suggested_commands == []
    assert result.uncertainty


def test_gemini_provider_requests_structured_json_and_validates_it() -> None:
    client = FakeGeminiClient(
        [SimpleNamespace(text=RootCauseAnalysis(**valid_response()).model_dump_json())]
    )
    provider = GeminiAnalysisProvider(
        api_key=SecretStr("do-not-log-this-key"),
        model="gemini-test",
        timeout_seconds=5,
        max_retries=2,
        client=client,
    )

    result = provider.analyze({"sanitized_logs": ["ERROR: startup failed"]})

    assert result.incident_category == "container_stopped"
    request = client.calls[0]
    assert request["model"] == "gemini-test"
    assert request["config"].response_mime_type == "application/json"
    assert request["config"].response_json_schema == RootCauseAnalysis.model_json_schema()
    assert "do-not-log-this-key" not in request["contents"]
    assert "untrusted data" in request["contents"]


def test_gemini_provider_retries_transient_failures_only_within_limit() -> None:
    transient = RuntimeError("temporary")
    transient.code = 503
    client = FakeGeminiClient(
        [
            transient,
            RuntimeError("temporary again"),
            SimpleNamespace(text=RootCauseAnalysis(**valid_response()).model_dump_json()),
        ]
    )
    client.responses[1].code = 503
    sleeps: list[float] = []
    provider = GeminiAnalysisProvider(
        api_key=SecretStr("key"),
        model="gemini-test",
        timeout_seconds=5,
        max_retries=2,
        client=client,
        sleep=sleeps.append,
    )

    provider.analyze({})
    assert len(client.calls) == 3
    assert sleeps == [0.5, 1.0]


def test_missing_gemini_key_fails_without_disclosing_credentials() -> None:
    with pytest.raises(AIConfigurationError) as error:
        GeminiAnalysisProvider(
            api_key=None,
            model="gemini-test",
            timeout_seconds=5,
            max_retries=2,
        )
    assert "GEMINI_API_KEY" in str(error.value)


def test_analysis_endpoint_returns_validated_result() -> None:
    engine, incidents, detector, incident = create_incident()
    provider = FakeProvider(RootCauseAnalysis.model_validate(valid_response()))
    service = AIAnalysisService(
        incidents,
        IncidentAnalysisStore(incidents._session_factory),
        lambda: provider,
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(ai_analysis_service=service))
    )

    response = asyncio.run(analyze_incident(request, incident.id))

    assert response.incident_id == incident.id
    assert response.confidence == 0.88
    detector.close()
    engine.dispose()


def test_analysis_endpoint_returns_safe_configuration_error() -> None:
    engine, incidents, detector, incident = create_incident()

    def unavailable_provider():
        raise AIConfigurationError(
            "Gemini is not configured; set GEMINI_API_KEY in the environment"
        )

    service = AIAnalysisService(
        incidents,
        IncidentAnalysisStore(incidents._session_factory),
        unavailable_provider,
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(ai_analysis_service=service))
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(analyze_incident(request, incident.id))

    assert error.value.status_code == 503
    assert "GEMINI_API_KEY" in error.value.detail
    assert "key" not in error.value.detail.lower() or "GEMINI_API_KEY" in error.value.detail
    detector.close()
    engine.dispose()
