"""Open WebSockets end when the access behind them is withdrawn.

A socket is authorized when it opens and can then live for days, while signing
out, deactivating an account or removing a grant takes effect on the next HTTP
request at once. The promise tested here is the socket's half: once a
revocation has been committed, by whatever process, the connection receives no
frame after the stated bound and is closed, and nobody else's connection
notices.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from anyio.from_thread import start_blocking_portal
from fastapi.testclient import TestClient
from sqlmodel import Session
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from app.api import live_access
from app.api.v1 import printers as printer_routes
from app.api.v1.jobs import _all_permitted
from app.db import admission
from app.db.models import Printer, User
from app.modules.identity.auth import SessionIdentity, create_access_token
from app.runtime import realtime
from tests.factories import (
    build_collection,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)

pytestmark = pytest.mark.usefixtures("threaded_hub_db")


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> float:
    """The same rule on a shorter clock."""
    monkeypatch.setattr(live_access, "RECHECK_SECONDS", 0.05)
    monkeypatch.setattr(live_access, "MAX_AGE_SECONDS", 0.2)
    return live_access.MAX_AGE_SECONDS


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

    def test_a_lost_grant_leaves_the_rest_of_the_library_reachable(
        self, client, db_session, admin, viewer, make_model, bound
    ) -> None:
        """Less access is not a sign-out: the client reconnects with what is left."""
        lost, kept = (build_collection(db_session, name) for name in ("Lost", "Kept"))
        for shelf in (lost, kept):
            grant_collection_role(db_session, viewer, shelf)
        gone = f"model:{make_model(collection=lost).id}"
        remaining = f"model:{make_model(collection=kept).id}"
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            ws.send_json({"subscribe": gone})
            assert ws.receive_json()["channel"] == gone
            client.delete(
                f"/api/v1/collections/{lost.id}/permissions/{viewer.id}",
                headers=_headers(admin),
            )
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            ws.send_json({"subscribe": gone})
            ws.send_json({"subscribe": remaining})
            assert ws.receive_json()["channel"] == remaining
            time.sleep(bound)
            notice = {"type": "derivative", "state": "ready"}
            _publish(client, remaining, notice)
            assert ws.receive_json() == notice

    def test_refuses_a_subscription_requested_after_revocation(
        self, client, db_session, viewer, make_model, monkeypatch
    ) -> None:
        monkeypatch.setattr(live_access, "RECHECK_SECONDS", 0.5)
        shelf = build_collection(db_session, "Shared shelf")
        grant_collection_role(db_session, viewer, shelf)
        channel = f"model:{make_model(collection=shelf).id}"
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            assert client.post(
                "/api/v1/auth/logout", headers=_headers(viewer)
            ).is_success

            ws.send_json({"subscribe": channel})

            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

    def test_confirms_many_channels_in_as_many_statements_as_one(
        self, db_session, viewer, printer, make_model, sql_statements
    ) -> None:
        """A page of followed Models must not multiply the periodic check."""
        shelf = build_collection(db_session, "Shared shelf")
        grant_collection_role(db_session, viewer, shelf)
        models = [f"model:{make_model(collection=shelf).id}" for _ in range(40)]
        own = {f"jobs:{viewer.id}", f"telemetry:printer:{printer.id}"}
        identity = SessionIdentity(viewer.id, viewer.auth_version)

        counts = []
        for followed in (models[:1], models):
            with sql_statements.recording() as log:
                assert _all_permitted(identity, frozenset(own.union(followed)))
            counts.append(log.count)

        assert counts[0] == counts[1] <= 3


class TestOtherConnections:
    def test_another_users_socket_keeps_receiving(
        self, client, db_session, admin, viewer, printer, bound
    ) -> None:
        other = build_user(db_session, "live-other")
        grant_printer_role(db_session, other, printer)
        frame = {"type": "update", "printer_id": printer.id, "data": {}}
        path = f"printers/{printer.id}"
        with (
            _connect(client, viewer, path) as ended,
            _connect(client, other, path) as kept,
        ):
            assert _remove_printer_grant(client, admin, viewer, printer).is_success
            with pytest.raises(WebSocketDisconnect):
                ended.receive_json()
            time.sleep(bound)
            _publish(client, f"printer:{printer.id}", frame)

            assert kept.receive_json() == frame

    def test_the_same_users_newer_session_keeps_receiving(
        self, client, db_session, viewer, bound
    ) -> None:
        notice = {"type": "job", "job_id": "j1"}
        with _connect(client, viewer, "events") as revoked:
            assert revoked.receive_json() == {"type": "resync"}
            assert client.post(
                "/api/v1/auth/logout", headers=_headers(viewer)
            ).is_success
            db_session.refresh(viewer)
            with _connect(client, viewer, "events") as current:
                assert current.receive_json() == {"type": "resync"}
                with pytest.raises(WebSocketDisconnect):
                    revoked.receive_json()
                time.sleep(bound)
                _publish(client, f"jobs:{viewer.id}", notice)

                assert current.receive_json() == notice

    def test_a_smaller_role_that_still_allows_viewing_keeps_the_socket(
        self, client, admin, viewer, printer, bound
    ) -> None:
        frame = {"type": "update", "printer_id": printer.id, "data": {}}
        with _connect(client, viewer, f"printers/{printer.id}") as ws:
            changed = client.put(
                f"/api/v1/printers/{printer.id}/permissions/{viewer.id}",
                json={"role": "view"},
                headers=_headers(admin),
            )
            assert changed.is_success, changed.text
            time.sleep(bound)
            _publish(client, f"printer:{printer.id}", frame)

            assert ws.receive_json() == frame


class TestRevocationTiming:
    def test_a_revocation_during_a_stream_of_frames_stops_it_within_the_bound(
        self, client, viewer, printer, bound
    ) -> None:
        """Frames keep arriving while the revocation commits, on real threads."""
        channel = f"printer:{printer.id}"
        stopped = threading.Event()

        def stream() -> None:
            while not stopped.is_set():
                _publish(client, channel, {"sent_at": time.monotonic()})

        received = []
        with (
            _connect(client, viewer, f"printers/{printer.id}") as ws,
            ThreadPoolExecutor(max_workers=1) as publisher,
        ):
            publishing = publisher.submit(stream)
            try:
                received.append(ws.receive_json()["sent_at"])
                assert client.post(
                    "/api/v1/auth/logout", headers=_headers(viewer)
                ).is_success
                revoked_at = time.monotonic()
                with pytest.raises(WebSocketDisconnect):
                    while True:
                        received.append(ws.receive_json()["sent_at"])
            finally:
                stopped.set()
            publishing.result(timeout=10)

        assert received[0] < revoked_at
        assert max(received) < revoked_at + bound

    def test_a_frame_is_withheld_when_the_periodic_check_is_late(
        self, client, viewer, printer, bound, monkeypatch
    ) -> None:
        monkeypatch.setattr(live_access, "RECHECK_SECONDS", 3600)
        with _connect(client, viewer, f"printers/{printer.id}") as ws:
            assert client.post(
                "/api/v1/auth/logout", headers=_headers(viewer)
            ).is_success
            time.sleep(bound)
            _publish(client, f"printer:{printer.id}", {"type": "update"})

            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 1008

    def test_an_idle_connection_is_closed(self, client, viewer, bound) -> None:
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            client.post("/api/v1/auth/logout", headers=_headers(viewer))

            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 1008

    def test_a_trashed_printer_ends_its_sockets(
        self, client, admin, printer, bound
    ) -> None:
        with _connect(client, admin, f"printers/{printer.id}") as ws:
            removed = client.delete(
                f"/api/v1/printers/{printer.id}", headers=_headers(admin)
            )
            assert removed.is_success, removed.text

            with pytest.raises(WebSocketDisconnect):
                while True:
                    ws.receive_json()


class TestUnverifiableAccess:
    def test_closes_when_the_database_cannot_answer(
        self, client, viewer, bound
    ) -> None:
        """A restore refuses new sessions while it switches databases."""
        with _connect(client, viewer, "events") as ws:
            assert ws.receive_json() == {"type": "resync"}
            admission.fence()
            try:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
            finally:
                admission.release()
        assert closed.value.code == 1011

    def test_closes_when_the_bus_gives_up_on_a_stalled_check(
        self, client, viewer, printer, bound, monkeypatch
    ) -> None:
        """An open socket that lost its notices would look healthy."""
        monkeypatch.setattr(live_access, "RECHECK_SECONDS", 3600)
        monkeypatch.setattr(realtime, "_SEND_TIMEOUT_S", 0.05)
        stalled, released = threading.Event(), threading.Event()
        may_watch = printer_routes._may_watch

        def answer(*args) -> bool:
            if stalled.is_set():
                released.wait(timeout=10)
            return may_watch(*args)

        monkeypatch.setattr(printer_routes, "_may_watch", answer)
        with _connect(client, viewer, f"printers/{printer.id}") as ws:
            time.sleep(bound)
            stalled.set()
            try:
                _publish(client, f"printer:{printer.id}", {"type": "update"})
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
            finally:
                released.set()
        assert closed.value.code == 1011
