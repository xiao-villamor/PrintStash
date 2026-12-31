"""Whether a printer without its own queue may receive commands, and who said so.

The answer guards heaters and motors, so permission belongs to one connection:
the address and the credential somebody looked at when they gave it. Pointing the
saved printer elsewhere, or restoring it where the credentials cannot be proved,
must stop the commands without anybody remembering to withdraw anything. The
server variable keeps working beside it, and the two never hide each other.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from printstash_core.printers import ProviderError
from printstash_core.printers.evidence import LAN_QUEUE_PROVIDERS
from pydantic import SecretStr
from sqlmodel import Session

from app.core.config import _overlay, settings
from app.db.models import Printer, PrinterProvider, RoutingStrategy
from app.db.models.types import MONITORING_PROVIDERS
from app.modules.printing import printer_jobs
from app.modules.printing.dispatch_leases import DispatchAttempt
from app.modules.printing.dispatch_readiness import proves_no_start
from app.modules.printing.native_dispatch import (
    DISPATCH_NOT_ALLOWED,
    Authorization,
    GrantSource,
    authorization,
    connection_address,
    require_standing_grant,
)
from tests._statements import StatementLog
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_printer_dispatch_grant,
    build_user,
)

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


class TestGrantReads:
    @pytest.fixture
    def fleet_of(self, db_session: Session) -> Callable[[int], None]:
        """Add this many allowed printers, each with one job that waits for any."""
        requester = build_user(db_session, "queue-owner", superuser=True)
        artifact = a_gcode_artifact(db_session, "Cube")

        def add(size: int) -> None:
            for _ in range(size):
                printer = build_printer(db_session, provider=PrinterProvider.DUET)
                build_printer_dispatch_grant(db_session, printer)
                build_print_job(
                    db_session,
                    artifact,
                    printer=None,
                    requested_by=requester.id,
                    routing_strategy=RoutingStrategy.LEAST_BUSY,
                )

        return add

    def test_choosing_a_printer_adds_no_query_per_grant(
        self,
        db_session: Session,
        fleet_of: Callable[[int], None],
        sql_statements: StatementLog,
    ) -> None:
        def claimed_with() -> int:
            with sql_statements.recording():
                attempt = printer_jobs._claim_next_sync()
            assert isinstance(attempt, DispatchAttempt)
            return sql_statements.count

        fleet_of(2)
        small = claimed_with()
        fleet_of(12)

        assert claimed_with() == small

    @pytest.mark.parametrize(
        "path", ["/api/v1/printers", "/api/v1/fleet/summary", "/api/v1/fleet/queue"]
    )
    def test_listing_adds_no_query_per_grant(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        fleet_of: Callable[[int], None],
        sql_statements: StatementLog,
        path: str,
    ) -> None:
        def statements() -> int:
            with sql_statements.recording():
                response = client.get(path, headers=auth_headers)
            assert response.status_code == 200, response.text
            return sql_statements.count

        fleet_of(2)
        statements()
        small = statements()
        fleet_of(12)

        assert statements() == small


class TestRequireStandingGrant:
    def test_passes_while_the_grant_stands(self, db_session: Session) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.DUET)
        grant = build_printer_dispatch_grant(db_session, printer)

        require_standing_grant(grant.printer_id, grant.connection_digest)

    def test_refuses_a_start_after_withdrawal(self, db_session: Session) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.DUET)
        grant = build_printer_dispatch_grant(db_session, printer)
        printer_id, digest = grant.printer_id, grant.connection_digest
        db_session.delete(grant)
        db_session.commit()

        with pytest.raises(ProviderError) as refused:
            require_standing_grant(printer_id, digest)

        assert refused.value.code == DISPATCH_NOT_ALLOWED
        assert proves_no_start(refused.value.code)
