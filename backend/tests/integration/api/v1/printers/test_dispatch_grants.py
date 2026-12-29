"""Allowing PrintStash to send to a printer it only watched.

Permission makes a machine heat and move on somebody else's request, so only a
superuser gives it, for the address they were looking at, and only after the
printer answered and named a model PrintStash can drive. Administering the
printer is not enough. Taking it away is always possible, and a server entry
stays visible instead of making the switch look broken.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.flashforge import FlashForgeClient
from pydantic import SecretStr
from sqlmodel import Session, select

from app.core.config import settings
from app.db.models import (
    AuditLog,
    Printer,
    PrinterDispatchGrant,
    PrinterProvider,
    PrinterRole,
)
from app.modules.printing import printer_provider
from app.modules.printing.printer_provider import (
    CrealityLanProvider,
    FlashForgeProvider,
    PrinterProviderRegistry,
)
from tests.factories import build_printer, build_printer_dispatch_grant

from ._helpers import grant_printer, user_headers

READY = {"status": "ready", "pid": 35}
Answer = dict[str, Any] | Exception


def _registry(answer: Answer, while_asked: Callable[[], None]) -> Any:
    async def reply(_request: httpx.Request) -> httpx.Response:
        while_asked()
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json={"code": 0, "detail": answer})

    class Socket:
        async def recv(self) -> str:
            assert not isinstance(answer, Exception)
            return json.dumps(answer)

    @asynccontextmanager
    async def connect(*_args: object, **_options: object) -> AsyncGenerator[Socket]:
        yield Socket()

    class AnsweringFlashforge(FlashForgeProvider):
        @classmethod
        def from_config(cls, config):
            return cls(
                FlashForgeClient.from_config(
                    config, transport=httpx.MockTransport(reply)
                )
            )

    class AnsweringCreality(CrealityLanProvider):
        @classmethod
        def from_config(cls, config):
            return cls(
                CrealityLanClient.from_config(config, websocket_connector=connect)
            )

    return PrinterProviderRegistry(
        {
            **printer_provider.PROVIDERS,
            PrinterProvider.FLASHFORGE: AnsweringFlashforge,
            PrinterProvider.CREALITY_LAN: AnsweringCreality,
        }
    )


@pytest.fixture
def answers(client: TestClient) -> Iterator[Callable[..., None]]:
    """What the printers of this test say when they are asked."""
    state = client.app.state
    initial = state.printer_provider_registry

    def answer(value: Answer, while_asked: Callable[[], None] = lambda: None) -> None:
        state.printer_provider_registry = _registry(value, while_asked)

    answer(READY)
    yield answer
    state.printer_provider_registry = initial


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, provider=PrinterProvider.FLASHFORGE)


def path(printer: Printer) -> str:
    return f"/api/v1/printers/{printer.id}/dispatch-grant"


def allow(client: TestClient, printer: Printer, headers: dict[str, str], **body: Any):
    address = printer.flashforge_url or printer.creality_url or "http://um.invalid"
    return client.put(path(printer), headers=headers, json={"address": address, **body})


def stored(session: Session, printer: Printer) -> PrinterDispatchGrant | None:
    session.expire_all()
    return session.get(PrinterDispatchGrant, printer.id)


def events(session: Session) -> list[AuditLog]:
    return list(
        session.exec(
            select(AuditLog).where(AuditLog.action.startswith("printer.dispatch_"))
        )
    )


class TestAllowDispatch:
    def test_makes_the_printer_a_queue_destination(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        response = allow(client, printer, auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["state"] == "granted"
        capabilities = client.get(
            f"/api/v1/printers/{printer.id}", headers=auth_headers
        ).json()["capabilities"]
        assert capabilities["can_start"] is True
        assert capabilities["can_upload"] is True

    def test_leaves_a_record_without_the_digest(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        allow(client, printer, auth_headers)

        grant = stored(db_session, printer)
        [event] = events(db_session)
        assert grant is not None
        assert (event.action, event.resource_type, event.resource_id) == (
            "printer.dispatch_granted",
            "printers",
            printer.id,
        )
        assert event.actor_id == grant.granted_by is not None
        assert json.loads(event.diff_json) == {"address": printer.flashforge_url}

    def test_gives_a_new_grant_after_a_changed_credential(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        build_printer_dispatch_grant(db_session, printer)
        printer.flashforge_check_code = "changed"
        db_session.add(printer)
        db_session.commit()
        before = client.get(path(printer), headers=auth_headers).json()

        response = allow(client, printer, auth_headers)

        assert before["state"] == "connection_changed"
        assert response.json()["state"] == "granted"

    @pytest.mark.parametrize("role", [None, PrinterRole.VIEW, PrinterRole.ADMIN])
    def test_refuses_everyone_but_a_superuser(
        self, client, db_session, printer, answers, role
    ) -> None:
        headers = user_headers(db_session, "operator")
        if role is not None:
            grant_printer(db_session, "operator", printer, role)

        response = allow(client, printer, headers)

        assert response.status_code == 403
        assert response.json()["detail"] == "admin_required"
        assert stored(db_session, printer) is None

    def test_refuses_a_read_only_token(
        self, client, db_session, printer, answers
    ) -> None:
        headers = user_headers(db_session, "boss", is_superuser=True, scope="read")

        assert allow(client, printer, headers).status_code == 401
        assert stored(db_session, printer) is None

    @pytest.mark.parametrize(
        ("provider", "answer", "code"),
        [
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {**READY, "pid": 38},
                "dispatch_model_unsupported",
                id="ad5x",
            ),
            pytest.param(
                PrinterProvider.CREALITY_LAN,
                {"state": 0, "model": "F008"},
                "dispatch_model_unsupported",
                id="k2-plus",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {**READY, "pid": 99},
                "dispatch_model_unknown",
                id="unlisted",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {"status": "ready"},
                "dispatch_model_unknown",
                id="unnamed",
            ),
        ],
    )
    def test_refuses_a_machine_it_cannot_drive(
        self, client, auth_headers, db_session, answers, provider, answer, code
    ) -> None:
        printer = build_printer(db_session, provider=provider)
        answers(answer)

        response = allow(client, printer, auth_headers)

        assert response.status_code == 409
        assert response.json()["detail"] == code
        assert stored(db_session, printer) is None

    def test_accepts_a_stock_k1(
        self, client, auth_headers, db_session, answers
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.CREALITY_LAN)
        answers({"state": 0, "model": "K1C"})

        assert allow(client, printer, auth_headers).json()["state"] == "granted"

    def test_refuses_a_printer_that_does_not_answer(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        answers(httpx.ConnectError("offline"))

        response = allow(client, printer, auth_headers)

        assert response.status_code == 502
        assert response.json()["detail"] == "provider_transport_error"
        assert stored(db_session, printer) is None

    def test_refuses_another_address_than_the_saved_one(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        response = allow(client, printer, auth_headers, address="http://old.invalid")

        assert response.status_code == 409
        assert response.json()["detail"] == "dispatch_connection_changed"
        assert stored(db_session, printer) is None

    def test_refuses_a_connection_edited_while_the_printer_answered(
        self, client, auth_headers, db_session, printer, answers
    ) -> None:
        def edit() -> None:
            printer.flashforge_check_code = "changed"
            db_session.add(printer)
            db_session.commit()

        answers(READY, edit)

        response = allow(client, printer, auth_headers)

        assert response.status_code == 409
        assert response.json()["detail"] == "dispatch_connection_changed"
        assert stored(db_session, printer) is None

    @pytest.mark.parametrize(
        ("provider", "fields", "code"),
        [
            pytest.param(
                PrinterProvider.ULTIMAKER,
                {},
                "dispatch_needs_server_pairing",
                id="ultimaker",
            ),
            pytest.param(
                PrinterProvider.MOONRAKER,
                {},
                "dispatch_grant_not_applicable",
                id="own-queue",
            ),
            pytest.param(
                PrinterProvider.FLASHFORGE,
                {"flashforge_check_code": None},
                "provider_credentials_missing",
                id="lost-credential",
            ),
        ],
    )
    def test_refuses_without_asking_the_printer(
        self, client, auth_headers, db_session, answers, provider, fields, code
    ) -> None:
        printer = build_printer(db_session, provider=provider, **fields)
        answers(READY, lambda: pytest.fail("the printer was asked"))

        response = allow(client, printer, auth_headers)

        assert response.status_code == 409
        assert response.json()["detail"] == code

    def test_reports_a_removed_printer(
        self, client, auth_headers, db_session, answers
    ) -> None:
        printer = build_printer(
            db_session, provider=PrinterProvider.FLASHFORGE, trashed=True
        )

        assert allow(client, printer, auth_headers).status_code == 404


class TestWithdrawDispatch:
    def test_stops_sending(self, client, auth_headers, db_session, printer) -> None:
        build_printer_dispatch_grant(db_session, printer)

        response = client.delete(path(printer), headers=auth_headers)

        assert response.json()["state"] == "off"
        assert stored(db_session, printer) is None
        assert [event.action for event in events(db_session)] == [
            "printer.dispatch_withdrawn"
        ]
        assert (
            client.get(f"/api/v1/printers/{printer.id}", headers=auth_headers).json()[
                "capabilities"
            ]["can_start"]
            is False
        )

    def test_repeats_without_a_second_record(
        self, client, auth_headers, db_session, printer
    ) -> None:
        response = client.delete(path(printer), headers=auth_headers)

        assert response.json()["state"] == "off"
        assert events(db_session) == []

    def test_refuses_a_printer_administrator(self, client, db_session, printer) -> None:
        build_printer_dispatch_grant(db_session, printer)
        headers = user_headers(db_session, "operator")
        grant_printer(db_session, "operator", printer, PrinterRole.ADMIN)

        assert client.delete(path(printer), headers=headers).status_code == 403
        assert stored(db_session, printer) is not None

    def test_shows_a_server_entry_that_still_applies(
        self, client, auth_headers, db_session, printer, monkeypatch
    ) -> None:
        build_printer_dispatch_grant(db_session, printer)
        monkeypatch.setitem(
            settings.frozen.native_printer_queues,
            f"flashforge:{printer.id}:{printer.flashforge_url}",
            SecretStr("enabled"),
        )

        response = client.delete(path(printer), headers=auth_headers)

        assert response.json()["state"] == "enabled_by_server"


class TestReadDispatch:
    def test_says_what_has_been_tried(self, client, auth_headers, printer) -> None:
        body = client.get(path(printer), headers=auth_headers).json()

        assert body["state"] == "off"
        assert body["address"] == printer.flashforge_url
        assert body["machines"] == [
            "Flashforge Adventurer 5M",
            "Flashforge Adventurer 5M Pro",
        ]
        assert body["evidence"] == [
            {"action": action, "level": "emulator_only"}
            for action in [
                "live_status",
                "upload",
                "start",
                "pause",
                "resume",
                "cancel",
            ]
        ]

    def test_ultimaker_waits_for_the_server(
        self, client, auth_headers, db_session
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.ULTIMAKER)

        assert (
            client.get(path(printer), headers=auth_headers).json()["state"]
            == "needs_server"
        )

    @pytest.mark.parametrize(
        ("role", "status"),
        [
            pytest.param(None, 403, id="stranger"),
            pytest.param(PrinterRole.CONTROL, 403, id="operator"),
            pytest.param(PrinterRole.ADMIN, 200, id="administrator"),
        ],
    )
    def test_needs_the_administrator_role(
        self, client, db_session, printer, role, status
    ) -> None:
        headers = user_headers(db_session, "somebody")
        if role is not None:
            grant_printer(db_session, "somebody", printer, role)

        assert client.get(path(printer), headers=headers).status_code == status
