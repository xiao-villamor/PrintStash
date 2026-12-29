"""Whether a printer without its own queue may receive commands, and who said so.

The answer guards heaters and motors, so permission belongs to one connection:
the address and the credential somebody looked at when they gave it. Pointing the
saved printer elsewhere, or restoring it where the credentials cannot be proved,
must stop the commands without anybody remembering to withdraw anything. The
server variable keeps working beside it, and the two never hide each other.
"""

from __future__ import annotations

import pytest
from printstash_core.printers.evidence import LAN_QUEUE_PROVIDERS
from pydantic import SecretStr
from sqlmodel import Session

from app.core.config import _overlay, settings
from app.db.models import Printer, PrinterProvider
from app.db.models.types import MONITORING_PROVIDERS
from app.modules.printing.native_dispatch import (
    Authorization,
    GrantSource,
    authorization,
    connection_address,
)
from tests.factories import build_printer, build_printer_dispatch_grant

GRANTABLE = sorted(MONITORING_PROVIDERS - {PrinterProvider.ULTIMAKER})
GRANTED = Authorization(GrantSource.PRINTER)


def allow_on_server(
    monkeypatch: pytest.MonkeyPatch, printer: Printer, value: str = "enabled"
) -> None:
    key = f"{printer.provider.value}:{printer.id}:{connection_address(printer)}"
    monkeypatch.setitem(settings.frozen.native_printer_queues, key, SecretStr(value))


class TestAuthorization:
    @pytest.mark.parametrize("provider", GRANTABLE)
    def test_accepts_a_grant_for_this_connection(
        self, db_session: Session, provider: PrinterProvider
    ) -> None:
        printer = build_printer(db_session, provider=provider)
        assert authorization(printer) is None

        build_printer_dispatch_grant(db_session, printer)

        assert authorization(printer) == GRANTED

    @pytest.mark.parametrize(
        ("provider", "change"),
        [
            pytest.param(
                PrinterProvider.CREALITY_LAN,
                {"creality_url": "ws://other.invalid:9999"},
                id="address",
            ),
            pytest.param(
                PrinterProvider.DUET, {"duet_password": "changed"}, id="new-password"
            ),
            pytest.param(
                PrinterProvider.RAISE3D,
                {"raise3d_password": "changed"},
                id="changed-password",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {"flashforge_check_code": "changed"},
                id="check-code",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {"flashforge_serial": "OTHER"},
                id="serial",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {"flashforge_check_code": None},
                id="lost-credential",
            ),
            pytest.param(
                PrinterProvider.DUET,
                {
                    "provider": PrinterProvider.CREALITY_LAN,
                    "creality_url": "http://duet.invalid",
                },
                id="provider",
            ),
        ],
    )
    def test_a_changed_connection_needs_a_new_grant(
        self,
        db_session: Session,
        provider: PrinterProvider,
        change: dict[str, object],
    ) -> None:
        printer = build_printer(db_session, provider=provider)
        build_printer_dispatch_grant(db_session, printer)
        assert authorization(printer) == GRANTED

        for field, value in change.items():
            setattr(printer, field, value)

        assert authorization(printer) is None

    def test_another_printer_at_the_same_address_has_none(
        self, db_session: Session
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.DUET)
        build_printer_dispatch_grant(db_session, printer)

        assert (
            authorization(build_printer(db_session, provider=PrinterProvider.DUET))
            is None
        )

    def test_a_restore_without_the_key_needs_a_new_grant(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.CREALITY_LAN)
        build_printer_dispatch_grant(db_session, printer)
        assert authorization(printer) == GRANTED

        monkeypatch.setitem(_overlay, "secrets_key", "another-installation")

        assert authorization(printer) is None

    @pytest.mark.parametrize("provider", GRANTABLE)
    def test_names_the_server_as_the_source(
        self,
        db_session: Session,
        provider: PrinterProvider,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = build_printer(db_session, provider=provider)

        allow_on_server(monkeypatch, printer)

        assert authorization(printer) == Authorization(GrantSource.SERVER)

    def test_a_grant_is_reported_before_the_server(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.DUET)
        allow_on_server(monkeypatch, printer)

        build_printer_dispatch_grant(db_session, printer)

        assert authorization(printer) == GRANTED

    def test_ultimaker_takes_its_pairing_from_the_server(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.ULTIMAKER)
        build_printer_dispatch_grant(db_session, printer)
        assert authorization(printer) is None

        allow_on_server(monkeypatch, printer, "id:key")

        assert authorization(printer) == Authorization(GrantSource.SERVER, "id:key")

    @pytest.mark.parametrize(
        ("provider", "value"),
        [
            pytest.param(PrinterProvider.DUET, "yes", id="other-word"),
            pytest.param(PrinterProvider.ULTIMAKER, "enabled", id="no-pairing"),
        ],
    )
    def test_ignores_a_malformed_server_entry(
        self,
        db_session: Session,
        provider: PrinterProvider,
        value: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = build_printer(db_session, provider=provider)

        allow_on_server(monkeypatch, printer, value)

        assert authorization(printer) is None


class TestConnectionAddress:
    def test_registry_covers_the_monitored_providers(self) -> None:
        assert {provider.value for provider in LAN_QUEUE_PROVIDERS} == {
            provider.value for provider in MONITORING_PROVIDERS
        }

    def test_ignores_a_provider_with_its_own_queue(self, db_session: Session) -> None:
        assert connection_address(build_printer(db_session)) is None
