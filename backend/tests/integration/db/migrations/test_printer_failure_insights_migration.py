"""Printer-against-fleet insights widen the kind constraint, and leave cleanly."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

REVISION = "7f8d53b8fac0"
PREVIOUS = "ffceb9869187"


def _config(db_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return config


def _evaluate(engine: Engine, kind: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO insight_evaluations (kind, evaluated_through) "
                "VALUES (:kind, CURRENT_TIMESTAMP)"
            ),
            {"kind": kind},
        )


def _kinds(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return sorted(
            connection.execute(text("SELECT kind FROM insight_evaluations")).scalars()
        )


class TestUpgrade:
    def test_accepts_a_printer_failure_evaluation(self, tmp_path: Path) -> None:
        config = _config(tmp_path / "upgrade.sqlite")
        command.upgrade(config, REVISION)
        engine = create_engine(f"sqlite:///{tmp_path / 'upgrade.sqlite'}")
        try:
            _evaluate(engine, "printer_failure")

            assert _kinds(engine) == ["printer_failure"]
        finally:
            engine.dispose()

    def test_was_refused_before_it(self, tmp_path: Path) -> None:
        config = _config(tmp_path / "before.sqlite")
        command.upgrade(config, PREVIOUS)
        engine = create_engine(f"sqlite:///{tmp_path / 'before.sqlite'}")
        try:
            with pytest.raises(IntegrityError):
                _evaluate(engine, "printer_failure")
        finally:
            engine.dispose()


class TestDowngrade:
    def test_removes_only_printer_failure_rows(self, tmp_path: Path) -> None:
        db_path = tmp_path / "downgrade.sqlite"
        config = _config(db_path)
        command.upgrade(config, REVISION)
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            _evaluate(engine, "printer_failure")
            _evaluate(engine, "segment_failure")

            command.downgrade(config, PREVIOUS)

            assert _kinds(engine) == ["segment_failure"]
        finally:
            engine.dispose()
