"""Run selected database-backed pytest cases against isolated PostgreSQL copies.

From backend, pass -p benchmarks.database.postgres_cases when invoking pytest.
The worker creates a template database on its own testcontainer. Every test
gets a new copy. SQLite-specific VM work and fault-injection cases still
belong to their original lane.
"""

from uuid import uuid4

import pytest
from sqlalchemy import create_engine, make_url


@pytest.fixture(scope="session")
def _postgres_template():
    from app.db.migrate import run_migrations
    from tests.conftest import _ensure_test_sentinels
    from tests.containers import fresh_postgres_database

    url = make_url(fresh_postgres_database("scale_template"))
    run_migrations(url.render_as_string(hide_password=False))
    template = create_engine(url)
    try:
        _ensure_test_sentinels(template)
    finally:
        template.dispose()
    server = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        yield server, url
    finally:
        server.dispose()


@pytest.fixture(autouse=True)
def _postgres_case(_patch_engine, _postgres_template, monkeypatch):
    from app.core.config import _overlay
    from app.db.session import (
        SQLiteSessionFactory,
        get_session_factory,
        override_session_factory,
    )

    server, template = _postgres_template
    database = "scale_case_" + uuid4().hex
    with server.connect() as control:
        control.exec_driver_sql(
            f'CREATE DATABASE "{database}" TEMPLATE "{template.database}"'
        )
    url = template.set(database=database)
    engine = create_engine(url)
    previous = get_session_factory()
    try:
        monkeypatch.setitem(
            _overlay, "db_url", url.render_as_string(hide_password=False)
        )
        override_session_factory(SQLiteSessionFactory(engine))
        yield
    finally:
        override_session_factory(previous)
        engine.dispose()
        with server.connect() as control:
            control.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')
