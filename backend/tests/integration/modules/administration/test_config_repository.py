"""Reading first-run state must leave an unconfigured vault untouched."""

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import SystemConfig
from app.modules.administration import config_repository


class TestIsConfigured:
    def test_is_configured_false_without_configured_at_or_users(
        self, db_session: Session
    ) -> None:
        assert config_repository.is_configured(db_session) is False
        assert db_session.get(SystemConfig, 1) is None

    def test_is_configured_false_when_configured_but_no_users(
        self, db_session: Session, make_system_config
    ) -> None:
        make_system_config(configured_at=utcnow())

        assert config_repository.is_configured(db_session) is False

    def test_reports_configured_when_setup_finished_with_a_user_present(
        self, db_session: Session, make_system_config, make_user
    ) -> None:
        make_system_config(configured_at=utcnow())
        make_user("setup-admin", superuser=True)

        assert config_repository.is_configured(db_session) is True
