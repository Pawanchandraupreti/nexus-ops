from app.db.session import normalize_database_url


def test_render_postgres_url_uses_psycopg3_driver() -> None:
    assert normalize_database_url("postgres://user:pass@db.example:5432/app") == (
        "postgresql+psycopg://user:pass@db.example:5432/app"
    )
    assert normalize_database_url("postgresql://user:pass@db.example:5432/app") == (
        "postgresql+psycopg://user:pass@db.example:5432/app"
    )


def test_explicit_database_driver_is_preserved() -> None:
    value = "postgresql+psycopg://user:pass@localhost:5442/app"
    assert normalize_database_url(value) == value
