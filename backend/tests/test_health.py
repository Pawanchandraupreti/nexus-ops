from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.api.routes import database_health, health


def test_health_returns_ok() -> None:
    assert health() == {"status": "ok"}


def test_database_health_checks_connection() -> None:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    with patch("app.api.routes.engine.connect", return_value=connection):
        response = database_health()

    assert response == {"status": "ok", "database": "connected"}
    connection.execute.assert_called_once()


def test_database_health_reports_unavailable_database() -> None:
    with (
        patch(
            "app.api.routes.engine.connect",
            side_effect=OperationalError("connect", {}, Exception("offline")),
        ),
        pytest.raises(HTTPException) as error,
    ):
        database_health()

    assert error.value.status_code == 503
