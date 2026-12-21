"""Open WebSockets end when the access behind them is withdrawn.

A socket is authorized when it opens and can then live for days, while signing
out, deactivating an account or removing a grant takes effect on the next HTTP
request at once. The promise tested here is the socket's half: once a
revocation has been committed, by whatever process, the connection receives no
frame after the stated bound and is closed, and nobody else's connection
notices.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import pytest
from anyio.from_thread import start_blocking_portal
from fastapi.testclient import TestClient
from sqlmodel import Session
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from app.db.models import Printer, User
from app.modules.identity.auth import create_access_token
from tests.factories import (
    build_collection,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)

pytestmark = pytest.mark.usefixtures("threaded_hub_db")


@pytest.fixture
def bound() -> float:
    return 5.0


@pytest.fixture
def client(client: TestClient) -> Iterator[TestClient]:
    """One event loop for every socket of a test, as in the real server."""
    with start_blocking_portal() as portal:
        client.portal = portal
        yield client


@pytest.fixture
def admin(db_session: Session) -> User:
    return build_user(db_session, "live-admin", superuser=True)


@pytest.fixture
def viewer(db_session: Session) -> User:
    return build_user(db_session, "live-viewer")


@pytest.fixture
def printer(db_session: Session, viewer: User) -> Printer:
    printer = build_printer(
        db_session, name="Watched", moonraker_url="http://watched.local"
    )
    grant_printer_role(db_session, viewer, printer)
    return printer


def _headers(user: User) -> dict[str, str]:
    token = create_access_token(
        user.id,
        user.username,
        scope="admin" if user.is_superuser else "write",
        auth_version=user.auth_version,
    )
    return {"Authorization": f"Bearer {token}"}


def _connect(client: TestClient, user: User, path: str) -> WebSocketTestSession:
    ticket_path = {"events": "ticket"}.get(path.split("/")[0], "ws-ticket")
    response = client.post(f"/api/v1/{path}/{ticket_path}", headers=_headers(user))
    assert response.status_code == 200, response.text
    return client.websocket_connect(
        f"/api/v1/{path}/ws?ticket={response.json()['ticket']}"
    )


def _publish(client: TestClient, channel: str, notice: dict) -> None:
    assert client.portal is not None
    client.portal.call(client.app.state.event_bus.publish, channel, notice)


def _sign_out(client: TestClient, admin: User, user: User, printer: Printer):
    return client.post("/api/v1/auth/logout", headers=_headers(user))


def _deactivate(client: TestClient, admin: User, user: User, printer: Printer):
    return client.delete(f"/api/v1/admin/users/{user.id}", headers=_headers(admin))


def _remove_account(client: TestClient, admin: User, user: User, printer: Printer):
    return client.delete(
        f"/api/v1/admin/users/{user.id}?remove=true", headers=_headers(admin)
    )


def _reset_password(client: TestClient, admin: User, user: User, printer: Printer):
    return client.post(
        f"/api/v1/admin/users/{user.id}/password",
        json={"password": "Another-password-1"},
        headers=_headers(admin),
    )


def _remove_printer_grant(
    client: TestClient, admin: User, user: User, printer: Printer
):
    return client.delete(
        f"/api/v1/printers/{printer.id}/permissions/{user.id}", headers=_headers(admin)
    )


Revocation = Callable[[TestClient, User, User, Printer], object]
SESSION_REVOCATIONS = [
    pytest.param(_sign_out, id="sign-out"),
    pytest.param(_deactivate, id="deactivated"),
    pytest.param(_remove_account, id="removed"),
    pytest.param(_reset_password, id="password-reset"),
]


class TestPrinterSocket:
    @pytest.mark.parametrize(
        "revoke",
        [
            *SESSION_REVOCATIONS,
            pytest.param(_remove_printer_grant, id="printer-grant-removed"),
        ],
    )
    def test_sends_no_telemetry_after_revocation(
        self, client, admin, viewer, printer, bound, revoke
    ) -> None:
        frame = {"type": "update", "printer_id": printer.id, "data": {}}
        with _connect(client, viewer, f"printers/{printer.id}") as ws:
            _publish(client, f"printer:{printer.id}", frame)
            assert ws.receive_json() == frame

            assert revoke(client, admin, viewer, printer).is_success
            time.sleep(bound)
            _publish(client, f"printer:{printer.id}", frame)

            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 1008


class TestEventsSocket:
    @pytest.mark.parametrize("revoke", SESSION_REVOCATIONS)
    def test_sends_no_notice_after_the_session_ends(
        self, client, admin, viewer, printer, bound, revoke
    ) -> None:
        notice = {"type": "job", "job_id": "j1"}
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}

            assert revoke(client, admin, viewer, printer).is_success
            time.sleep(bound)
            _publish(client, f"jobs:{viewer.id}", notice)

            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 1008

    def test_sends_no_model_notice_after_the_collection_grant_is_removed(
        self, client, db_session, admin, viewer, make_model, bound
    ) -> None:
        shelf = build_collection(db_session, "Shared shelf")
        grant_collection_role(db_session, viewer, shelf)
        channel = f"model:{make_model(collection=shelf).id}"
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            ws.send_json({"subscribe": channel})
            assert ws.receive_json()["channel"] == channel

            removed = client.delete(
                f"/api/v1/collections/{shelf.id}/permissions/{viewer.id}",
                headers=_headers(admin),
            )
            assert removed.is_success, removed.text
            time.sleep(bound)
            _publish(client, channel, {"type": "derivative", "state": "ready"})

            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

    def test_sends_no_admin_notice_after_demotion(
        self, client, db_session, admin, bound
    ) -> None:
        demoted = build_user(db_session, "second-admin", superuser=True)
        with _connect(client, demoted, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}

            changed = client.patch(
                f"/api/v1/admin/users/{demoted.id}",
                json={"is_superuser": False},
                headers=_headers(admin),
            )
            assert changed.is_success, changed.text
            time.sleep(bound)
            _publish(client, "work:admin", {"type": "job", "job_id": "system"})

            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
