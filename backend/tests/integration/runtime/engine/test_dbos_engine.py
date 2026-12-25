"""How the engine opens its own SQLite file, and how its step call type-checks.

DBOS leaves that file in rollback-journal mode with full synchronisation, so
every queue poll and checkpoint excluded every other and forced a journal to
disk. The engine opens it the way the application opens its own database.

The step call is checked against the DBOS signatures this checkout installs.
Its options used to be an untyped mapping behind an ignore, so a misspelled
option or a changed DBOS signature reached a running Job before anyone saw it.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys

import pytest

from app.core.config import _overlay
from app.modules.work.catalog import WorkCatalog, default_lanes
from app.runtime.engine.dbos_engine import DbosJobEngine, _sqlite_system_connection
from tests.paths import BACKEND_DIR


class TestSqliteSystemConnection:
    def test_opens_the_file_in_write_ahead_mode(self, tmp_path) -> None:
        connection = _sqlite_system_connection(f"sqlite:///{tmp_path / 'e.sqlite'}")()
        try:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        finally:
            connection.close()

    @pytest.mark.parametrize(("setting", "level"), [("NORMAL", 1), ("FULL", 2)])
    def test_follows_the_configured_synchronisation(
        self, tmp_path, monkeypatch, setting, level
    ) -> None:
        monkeypatch.setitem(_overlay, "sqlite_synchronous", setting)
        connection = _sqlite_system_connection(f"sqlite:///{tmp_path / 'e.sqlite'}")()
        try:
            assert connection.execute("PRAGMA synchronous").fetchone() == (level,)
        finally:
            connection.close()

    def test_waits_out_a_locked_file(self, tmp_path) -> None:
        connection = _sqlite_system_connection(f"sqlite:///{tmp_path / 'e.sqlite'}")()
        try:
            assert connection.execute("PRAGMA busy_timeout").fetchone() == (30_000,)
        finally:
            connection.close()

    def test_converts_a_file_left_in_rollback_journal_mode(self, tmp_path) -> None:
        path = tmp_path / "old.sqlite"
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE kept (value TEXT)")
        old.execute("INSERT INTO kept VALUES ('row')")
        old.commit()
        old.close()

        connection = _sqlite_system_connection(f"sqlite:///{path}")()
        try:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert connection.execute("SELECT value FROM kept").fetchall() == [("row",)]
        finally:
            connection.close()

    def test_is_usable_from_another_thread(self, tmp_path) -> None:
        import threading

        connection = _sqlite_system_connection(f"sqlite:///{tmp_path / 'e.sqlite'}")()
        seen: list[tuple[int]] = []
        worker = threading.Thread(
            target=lambda: seen.append(connection.execute("SELECT 1").fetchone())
        )
        worker.start()
        worker.join()
        connection.close()

        assert seen == [(1,)]

    def test_refuses_a_database_without_a_file(self) -> None:
        with pytest.raises(ValueError, match="file_backed_sqlite"):
            _sqlite_system_connection("sqlite://")

    def test_a_sqlite_engine_hands_dbos_that_connection(self, tmp_path) -> None:
        engine = DbosJobEngine(
            WorkCatalog(lanes=default_lanes()),
            system_database_url=f"sqlite:///{tmp_path / 'e.sqlite'}",
            schema=None,
            executor_id="test",
        )

        connection = engine._config()["db_engine_kwargs"]["creator"]()
        try:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        finally:
            connection.close()

    def test_a_postgres_engine_keeps_the_library_connection(self) -> None:
        engine = DbosJobEngine(
            WorkCatalog(lanes=default_lanes()),
            system_database_url="postgresql+psycopg://vault:pw@db:5432/vault",
            schema="dbos",
            executor_id="test",
        )

        assert "db_engine_kwargs" not in engine._config()


STEP_CALLS = """\
from typing import assert_type

from dbos import DBOS

from app.modules.work.contracts import NO_RETRY, RetryPolicy, StepRunner
from app.runtime.engine.dbos_engine import _DbosRunner
from app.runtime.engine.inline import _Runner

runner = _DbosRunner()


def measure() -> int:
    return 7


def scale(value: int) -> int:
    return value


"""


class TestStepSignature:
    @staticmethod
    def _check(tmp_path, call: str) -> subprocess.CompletedProcess[str]:
        source = tmp_path / "step_call.py"
        source.write_text(f"{STEP_CALLS}{call}\n")
        return subprocess.run(
            [sys.executable, "scripts/check_ty.py", str(source)],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            timeout=60,
        )

    @pytest.mark.parametrize("runner_type", ["StepRunner", "_Runner", "_DbosRunner"])
    def test_job_admission_preserves_an_absent_result(self, tmp_path, runner_type):
        result = self._check(
            tmp_path,
            f"""
def begin() -> dict[str, str] | None:
    return None


def execute(steps: {runner_type}) -> None:
    assert_type(steps.run("begin", begin, NO_RETRY), dict[str, str] | None)
""",
        )

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(
                'assert_type(runner.run("measure", measure, NO_RETRY), int)',
                id="single-attempt",
            ),
            pytest.param(
                'assert_type(runner.run("measure", measure, '
                "RetryPolicy(max_attempts=3, retry_on=(OSError,))), int)",
                id="retried",
            ),
            pytest.param(
                'assert_type(DBOS.run_step({"name": "measure"}, measure), int)',
                id="dbos",
            ),
        ],
    )
    def test_a_step_keeps_the_type_its_callback_returns(self, tmp_path, call):
        result = self._check(tmp_path, call)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("call", "rule"),
        [
            pytest.param(
                'label: str = runner.run("measure", measure, NO_RETRY)',
                "invalid-assignment",
                id="result-used-as-another-type",
            ),
            pytest.param(
                'runner.run("scale", scale, NO_RETRY)',
                "invalid-argument-type",
                id="callback-needing-an-argument",
            ),
            pytest.param(
                'runner.run("measure", measure(), NO_RETRY)',
                "invalid-argument-type",
                id="callback-already-called",
            ),
            pytest.param(
                'DBOS.run_step({"name": "measure", "max_attempts": "3"}, measure)',
                "invalid-argument-type",
                id="option-of-another-type",
            ),
            pytest.param(
                'DBOS.run_step({"name": "measure", "attempts": 3}, measure)',
                "unknown-typed-dict-constructor-key",
                id="unknown-option",
            ),
        ],
    )
    def test_an_incompatible_step_call_is_a_type_error(self, tmp_path, call, rule):
        result = self._check(tmp_path, call)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"error[{rule}]" in result.stdout
