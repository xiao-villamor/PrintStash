"""When a worker may bind the vault: after the API's first-run setup.

A worker reads the vault's configuration once. Started beside a fresh API, as
the advanced Compose file does, it used to bind the defaults it found before
setup gave the vault its storage and identity, and ran every Job against them
until restarted (#633): a NAS scan failed with ``root_marker_mismatch``.
"""

from __future__ import annotations

from sqlmodel import Session

from app import worker
from app.modules.administration import runtime_config
from tests.factories import build_user


class TestVaultSetUp:
    def test_waits_while_setup_has_not_run(self, db_session: Session) -> None:
        assert worker._vault_set_up() is False  # noqa: SLF001

    def test_waits_for_the_storage_identity(self, db_session: Session) -> None:
        build_user(db_session, superuser=True)
        config = runtime_config.get_config(db_session)
        config.storage_identity = None
        runtime_config.mark_configured(db_session)

        assert worker._vault_set_up() is False  # noqa: SLF001

    def test_proceeds_once_setup_has_finished(self, db_session: Session) -> None:
        build_user(db_session, superuser=True)
        runtime_config.ensure_storage_identity(db_session)
        runtime_config.mark_configured(db_session)

        assert worker._vault_set_up() is True  # noqa: SLF001
