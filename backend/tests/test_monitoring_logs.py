from types import SimpleNamespace

import docker
import pytest
from docker.errors import NotFound

from app.api import monitoring_routes


def test_container_id_validation_rejects_non_engine_targets() -> None:
    assert monitoring_routes.is_valid_container_id("a" * 64)
    assert monitoring_routes.is_valid_container_id("b" * 12)
    assert not monitoring_routes.is_valid_container_id("../not-a-container")
    assert not monitoring_routes.is_valid_container_id("short")


def test_container_logs_are_fetched_and_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeContainer:
        def logs(self, **kwargs: object) -> bytes:
            assert kwargs == {"tail": 25, "timestamps": True}
            return b"ERROR password=hunter2 connection failed\n"

    class FakeClient:
        containers = SimpleNamespace(get=lambda container_id: FakeContainer())
        closed = False

        def close(self) -> None:
            self.closed = True

    client = FakeClient()
    monkeypatch.setattr(docker, "from_env", lambda **_: client)
    result = monitoring_routes.fetch_sanitized_container_logs("a" * 64, tail=25)

    assert result == ["ERROR password=[REDACTED] connection failed"]
    assert client.closed


def test_missing_container_is_reported_by_docker_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeClient:
        containers = SimpleNamespace(get=lambda _: (_ for _ in ()).throw(NotFound("missing")))

        def close(self) -> None:
            pass

    monkeypatch.setattr(docker, "from_env", lambda **_: FakeClient())
    with pytest.raises(NotFound):
        monitoring_routes.fetch_sanitized_container_logs("b" * 64, tail=100)
