"""Reading first-run state must leave an unconfigured vault untouched."""

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import SystemConfig
from app.db.setup_state import is_configured, spoolman_enabled
from tests._statements import StatementLog
from tests.factories.protocols import MakeSystemConfig


class TestIsConfigured:
    def test_is_configured_false_without_configured_at_or_users(
        self, db_session: Session
    ) -> None:
        assert is_configured(db_session) is False
        assert db_session.get(SystemConfig, 1) is None

    def test_is_configured_false_when_configured_but_no_users(
        self, db_session: Session, make_system_config
    ) -> None:
        make_system_config(configured_at=utcnow())

        assert is_configured(db_session) is False

    def test_reports_configured_when_setup_finished_with_a_user_present(
        self, db_session: Session, make_system_config, make_user
    ) -> None:
        make_system_config(configured_at=utcnow())
        make_user("setup-admin", superuser=True)

        assert is_configured(db_session) is True


class TestSpoolmanEnabled:
    @pytest.mark.parametrize("enabled", [True, False], ids=["enabled", "disabled"])
    def test_reads_the_saved_switch(
        self, db_session: Session, make_system_config: MakeSystemConfig, enabled: bool
    ) -> None:
        make_system_config(spoolman_enabled=enabled)

        assert spoolman_enabled(db_session) is enabled

    def test_defaults_to_off_without_inserting_config(
        self, db_session: Session, sql_statements: StatementLog
    ) -> None:
        assert db_session.get(SystemConfig, 1) is None

        with sql_statements.recording():
            assert spoolman_enabled(db_session) is False

        assert not any(
            statement.sql.lstrip().upper().startswith("INSERT")
            for statement in sql_statements.statements
        )
        assert db_session.get(SystemConfig, 1) is None
