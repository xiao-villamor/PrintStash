"""A printer has one outstanding dispatch, even if its reply never arrives.

Generate short histories at the status, upload and start boundaries. The
provider stands still during each competing operation. Only the test knows
whether the printer received a command, independently of the server's receipt.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum, auto
from functools import partial
from threading import Event
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.core.time import ensure_utc
from app.db.models import (
    CollectionRole,
    PrinterDispatchLease,
    PrinterFile,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    User,
)
from app.db.session import get_session_factory
from app.modules.printing import dispatch_leases, printer_jobs
from app.modules.printing.printer_provider import (
    BambuLanProvider,
    ProviderError,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

UNKNOWN = "dispatch_outcome_unknown"


class Action(StrEnum):
    BUSY = auto()
    FAIL_UPLOAD = auto()
    WITHDRAW = auto()
    REVOKE_SESSION = auto()
    DUPLICATE = auto()
    CROSS_ROUTE = auto()
    LAST_TICK = auto()
    EXPIRE = auto()
    REJECT = auto()
    LOSE_REPLY = auto()


@dataclass(frozen=True)
class Outcome:
    commands: tuple[str, ...]
    error: str | None = None

    @property
    def uploaded(self) -> bool:
        return "upload" in self.commands and self.error != "printer_offline"


def _path(route):
    return ("status", "start") if route == "start" else ("status", "upload", "start")


def _histories():
    """Only offer actions enabled at this point in a single attempt."""
    for route in ("send", "start", "queue"):
        path = _path(route)
        yield route, "status", (Action.BUSY,)
        if route != "queue":
            yield route, "status", (Action.DUPLICATE,)
        if "upload" in path:
            yield route, "upload", (Action.FAIL_UPLOAD,)
        for boundary in path[:-1]:
            yield route, boundary, (Action.WITHDRAW,)
        for boundary in path:
            yield route, boundary, (Action.REVOKE_SESSION,)
        for age in (Action.LAST_TICK, Action.EXPIRE):
            yield route, path[-2], (age,)
        for action in (Action.CROSS_ROUTE, Action.WITHDRAW):
            yield route, "start", (action,)
            yield route, "start", (action, Action.LOSE_REPLY)
        yield route, "start", (Action.REJECT,)
        yield route, "start", (Action.EXPIRE,)


def _predict(route: str, boundary: str, actions: tuple[Action, ...]) -> Outcome:
    """Withdrawal or revocation before issue can prevent the next command.

    A rejection is definitive. Neither silence nor the passage of time is
    evidence that a command didn't reach the printer.
    """
    path = _path(route)
    issued = path[: path.index(boundary) + 1]
    for action in actions:
        match action:
            case Action.BUSY:
                return Outcome(issued, "printer_busy")
            case Action.FAIL_UPLOAD:
                return Outcome(issued, "printer_offline")
            case Action.WITHDRAW if "start" not in issued:
                return Outcome(issued, "revision_unavailable")
            case Action.REVOKE_SESSION if "start" not in issued:
                return Outcome(issued, "printer_permission_denied")
            case Action.EXPIRE | Action.LOSE_REPLY:
                return Outcome(issued, UNKNOWN)
            case Action.REJECT:
                return Outcome(issued, "provider_command_rejected")
    return Outcome(path)


def _advance_to_expiry(monkeypatch, *, last_tick=False):
    with get_session_factory().scoped_session() as session:
        acquired = session.exec(select(PrinterDispatchLease.acquired_at)).one()
    now = ensure_utc(acquired) + timedelta(minutes=30)
    if last_tick:
        now -= timedelta(microseconds=1)
    monkeypatch.setattr(dispatch_leases, "utcnow", lambda: now)
    monkeypatch.setattr(printer_jobs, "utcnow", lambda: now)


@pytest.fixture
def target(db_session, make_printer):
    artifact = a_gcode_artifact(db_session)
    get_backend().write_bytes(b"G28\n", artifact.path)
    printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
    return printer, artifact


def _post(client, headers, printer_id, file_id, route):
    options = (
        {"start_print": True} if route == "send" else {"remote_filename": "part.gcode"}
    )
    return client.post(
        f"/api/v1/printers/{printer_id}/{route}",
        headers=headers,
        json={"file_id": file_id, **options},
    )


def _leased():
    """A start also asks before it records anything; no attempt exists yet."""
    with get_session_factory().scoped_session() as session:
        return session.exec(select(PrinterDispatchLease)).first() is not None


def _simulate(
    monkeypatch, client, auth_headers, revision, submit, route, boundary, actions
):
    """Run competing actions to completion before returning a provider reply."""
    commands = []
    completed = []
    attempts = []

    async def receive(command):
        commands.append(command)
        if command == "start":
            with get_session_factory().scoped_session() as session:
                lease = session.exec(select(PrinterDispatchLease)).one()
                job = session.get_one(PrintJob, lease.job_id)
                assert job.start_requested_at is not None
                assert job.start_confirmed_at is None
                attempts.append((job.id, job.dispatch_attempts))
        if command != boundary or commands.count(command) > 1:
            return
        for action in actions:
            if action == Action.WITHDRAW:
                removal = await asyncio.to_thread(
                    client.delete, revision, headers=auth_headers
                )
                assert removal.status_code == 200, removal.text
            elif action == Action.REVOKE_SESSION:
                with get_session_factory().scoped_session() as session:
                    actor = session.exec(
                        select(User).where(User.username == "test-writer")
                    ).one()
                    actor.auth_version += 1
                    session.commit()
            elif action in (Action.DUPLICATE, Action.CROSS_ROUTE):
                other = "send" if route == "start" else "start"
                conflict = await asyncio.to_thread(
                    submit, route if action == Action.DUPLICATE else other
                )
                assert conflict.status_code == 409, conflict.text
                assert conflict.json()["detail"] == "printer_not_ready"
            elif action in (Action.EXPIRE, Action.LAST_TICK):
                _advance_to_expiry(monkeypatch, last_tick=action == Action.LAST_TICK)
                if command == "start":
                    assert printer_jobs.reconcile_stranded_dispatches() == 1
            completed.append(action)
            if action == Action.REJECT:
                raise ProviderError("rejected", code="provider_command_rejected")
            if action == Action.LOSE_REPLY:
                raise ProviderError("no response", code=UNKNOWN)
            if action == Action.FAIL_UPLOAD:
                raise ProviderError("upload failed", code="printer_offline")

    async def status(_provider):
        if not _leased():
            return {"result": {"status": {"print_stats": {"state": "ready"}}}}
        await receive("status")
        state = (
            "printing" if completed == [Action.BUSY] and len(commands) == 1 else "ready"
        )
        return {"result": {"status": {"print_stats": {"state": state}}}}

    async def upload(_provider, _local, _name):
        await receive("upload")
        return {}

    async def start(_provider, _name):
        await receive("start")
        return {}

    monkeypatch.setattr(BambuLanProvider, "query_status", status)
    monkeypatch.setattr(BambuLanProvider, "upload", upload)
    monkeypatch.setattr(BambuLanProvider, "start", start)
    return commands, completed, attempts


def _check_outcome(db_session, printer_id, file_id, route, expected):
    db_session.expire_all()
    jobs = db_session.exec(select(PrintJob)).all()
    leases = db_session.exec(select(PrinterDispatchLease.job_id)).all()
    assert db_session.exec(select(PrinterFile.file_id)).all() == (
        [file_id] if expected.uploaded else []
    )
    if expected.error == "printer_busy":
        assert leases == []
        if route != "queue":
            assert jobs == []
            return None
        [waiting] = jobs
        assert (waiting.state, waiting.error) == ("queued", None)
        assert waiting.start_requested_at is None
        assert waiting.finished_at is None
        return waiting
    [job] = jobs
    assert (job.printer_id, job.file_id) == (printer_id, file_id)
    assert job.state == ("failed" if expected.error else "started")
    assert job.error == expected.error
    assert (job.start_requested_at is not None) == ("start" in expected.commands)
    assert (job.start_confirmed_at is not None) == (expected.error is None)
    assert (job.finished_at is not None) == (expected.error is not None)
    assert job.retryable == (route == "queue" and expected.error not in (None, UNKNOWN))
    assert leases == ([job.id] if expected.error == UNKNOWN else [])
    return job


@pytest.mark.usefixtures("threaded_hub_db")
class TestDispatchSequences:
    @pytest.mark.parametrize("route", ["send", "start"], ids=str)
    @pytest.mark.parametrize(
        ("role", "reason"),
        [
            pytest.param(PrinterRole.VIEW, "printer_permission_denied", id="view"),
            pytest.param(
                PrinterRole.PRINT, "root_collection_admin_required", id="no-edit"
            ),
        ],
    )
    def test_requires_both_grants(
        self, target, client, db_session, monkeypatch, route, role, reason
    ):
        printer, artifact = target
        headers = user_headers(db_session, "operator")
        grant_printer(db_session, "operator", printer, role)
        commands = []

        async def unexpected(_provider, *args):
            commands.append(args)
            raise AssertionError("unauthorized provider traffic")

        for method in ("query_status", "upload", "start"):
            monkeypatch.setattr(BambuLanProvider, method, unexpected)

        response = _post(client, headers, printer.id, artifact.id, route)

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == reason
        assert commands == []
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("route", ["send", "start"])
    @pytest.mark.parametrize(
        ("change", "error"),
        [
            ("keep", None),
            ("printer", "printer_permission_denied"),
            ("collection", "collection_permission_denied"),
        ],
    )
    def test_operator_grants_after_status(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_printer,
        make_collection,
        grant_role,
        grant_printer_role,
        monkeypatch,
        route,
        change,
        error,
    ):
        operator = make_user()
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        folder = make_collection()
        artifact = a_gcode_artifact(db_session, collection=folder)
        get_backend().write_bytes(b"G28\n", artifact.path)
        grants = {
            "printer": grant_printer_role(operator, printer, PrinterRole.PRINT),
            "collection": grant_role(operator, folder, CollectionRole.EDIT),
        }
        grant = grants.get(change)
        if grant is not None:
            grant_key = type(grant), grant.id
        commands = []

        async def status(_provider):
            if _leased():
                commands.append("status")
            if grant is not None and _leased():
                with get_session_factory().scoped_session() as control:
                    control.delete(control.get_one(*grant_key))
                    control.commit()
            return {"result": {"status": {"print_stats": {"state": "ready"}}}}

        async def upload(_provider, _local, _name):
            commands.append("upload")
            return {}

        async def start(_provider, _name):
            commands.append("start")
            return {}

        monkeypatch.setattr(BambuLanProvider, "query_status", status)
        monkeypatch.setattr(BambuLanProvider, "upload", upload)
        monkeypatch.setattr(BambuLanProvider, "start", start)
        response = _post(client, headers_for(operator), printer.id, artifact.id, route)

        assert response.status_code == (403 if error else 200), response.text
        if error:
            assert response.json()["detail"] == error
        expected = Outcome(("status",) if error else _path(route), error)
        assert tuple(commands) == expected.commands
        _check_outcome(db_session, printer.id, artifact.id, route, expected)

    @pytest.mark.parametrize(
        ("route", "boundary", "actions"),
        [
            pytest.param(
                route, boundary, actions, id="-".join((route, boundary, *actions))
            )
            for route, boundary, actions in _histories()
        ],
    )
    def test_dispatch_sequence(
        self,
        target,
        client,
        auth_headers,
        db_session,
        app,
        monkeypatch,
        route,
        boundary,
        actions,
    ):
        expected = _predict(route, boundary, actions)
        printer, artifact = target
        printer_id, file_id = printer.id, artifact.id
        revision = f"/api/v1/models/{artifact.model_id}/files/{file_id}/revision"
        submit = partial(_post, client, auth_headers, printer_id, file_id)
        builder = partial(
            get_provider_client, registry=app.state.printer_provider_registry
        )
        commands, completed, attempts = _simulate(
            monkeypatch,
            client,
            auth_headers,
            revision,
            submit,
            route,
            boundary,
            actions,
        )
        if route == "queue":
            queued = client.post(
                "/api/v1/fleet/queue",
                headers=auth_headers,
                json={
                    "file_id": file_id,
                    "printer_id": printer_id,
                    "strategy": "manual",
                },
            )
            assert queued.status_code == 201, queued.text
            waits = expected.error == "printer_busy"
            assert asyncio.run(printer_jobs.dispatch_next(builder)) == (
                None if waits else queued.json()["id"]
            )
        else:
            response = submit(route)
            if boundary == "start" and Action.EXPIRE in actions:
                assert response.status_code == 200, response.text
                assert response.json()["state"] == "failed"
                assert response.json()["error"] == UNKNOWN
            elif expected.error == "printer_permission_denied":
                assert response.status_code == 403, response.text
                assert response.json()["detail"] == expected.error
            elif expected.error:
                conflict = expected.error in {
                    "printer_busy",
                    "revision_unavailable",
                }
                assert response.status_code == (409 if conflict else 502), response.text
                assert response.json()["detail"] == expected.error
            else:
                assert response.status_code == 200, response.text
                assert response.json()["state"] == "started"

        assert tuple(completed) == actions
        assert tuple(commands) == expected.commands
        job = _check_outcome(db_session, printer_id, file_id, route, expected)

        if expected.error == UNKNOWN:
            assert job is not None
            _advance_to_expiry(monkeypatch)
            assert printer_jobs.reconcile_stranded_dispatches() == 0
            retry = client.post(
                f"/api/v1/fleet/queue/{job.id}/retry", headers=auth_headers
            )
            assert retry.status_code == 400, retry.text
            assert retry.json()["detail"] == "queue_job_not_retryable"
            if Action.WITHDRAW not in actions:
                blocked = submit("start")
                assert blocked.status_code == 409, blocked.text
                assert blocked.json()["detail"] == "printer_not_ready"
            assert asyncio.run(printer_jobs.dispatch_next(builder)) is None
            db_session.refresh(job)
            assert job.error == UNKNOWN
            assert db_session.exec(select(PrintJob.id)).one() == job.id
            assert db_session.exec(select(PrinterDispatchLease.job_id)).one() == job.id
            assert tuple(commands) == expected.commands
        elif expected.error in (
            "printer_busy",
            "printer_offline",
            "provider_command_rejected",
        ):
            if route == "queue":
                assert job is not None
                if expected.error != "printer_busy":
                    retry = client.post(
                        f"/api/v1/fleet/queue/{job.id}/retry", headers=auth_headers
                    )
                    assert retry.status_code == 200, retry.text
                assert asyncio.run(printer_jobs.dispatch_next(builder)) == job.id
            else:
                retry = submit(route)
                assert retry.status_code == 200, retry.text
            db_session.expire_all()
            assert tuple(commands) == expected.commands + _path(route)
            assert db_session.exec(select(PrinterDispatchLease)).all() == []
            started = db_session.exec(
                select(PrintJob).where(PrintJob.state == "started")
            ).one()
            assert started.start_confirmed_at is not None
            if route == "queue":
                assert started.id == queued.json()["id"]
                assert started.dispatch_attempts == 2
            elif job is not None:
                assert started.id != job.id
                assert job.state == "failed"

        assert len(attempts) == commands.count("start")
        assert len(set(attempts)) == len(attempts)


@pytest.fixture
def printer_boundary(monkeypatch):
    """A Bambu printer that says it is ready and does what the test scripts."""
    script = SimpleNamespace(upload=[], start=[], commands=[])

    async def status(_provider):
        return {"result": {"status": {"print_stats": {"state": "ready"}}}}

    async def receive(command, steps):
        script.commands.append(command)
        if steps:
            await asyncio.to_thread(steps.pop(0))
        return {}

    monkeypatch.setattr(BambuLanProvider, "query_status", status)
    monkeypatch.setattr(
        BambuLanProvider, "upload", lambda *_: receive("upload", script.upload)
    )
    monkeypatch.setattr(
        BambuLanProvider, "start", lambda *_: receive("start", script.start)
    )
    return script


def _fleet_post(client, headers, path, payload=None):
    response = client.post(
        f"/api/v1/fleet/queue{path}", headers=headers, json=payload or {}
    )
    assert response.status_code in (200, 201), response.text
    return response.json()


def _lease_holders():
    with get_session_factory().scoped_session() as session:
        return session.exec(select(PrinterDispatchLease.job_id)).all()


@pytest.mark.usefixtures("threaded_hub_db")
class TestAdmittedStart:
    """Once a start is admitted the printer may be printing, whatever else happens."""

    def test_closing_the_job_by_hand_does_not_free_its_printer(
        self, target, client, auth_headers, app, printer_boundary
    ):
        printer, artifact = target
        job = _fleet_post(
            client,
            auth_headers,
            "",
            {"file_id": artifact.id, "printer_id": printer.id, "strategy": "manual"},
        )
        replies = []

        def close_then_send_another():
            replies.append(
                client.post(
                    f"/api/v1/fleet/queue/{job['id']}/resolve",
                    headers=auth_headers,
                    json={"resolution": "cancelled"},
                )
            )
            replies.append(_post(client, auth_headers, printer.id, artifact.id, "send"))

        printer_boundary.start.append(close_then_send_another)

        asyncio.run(
            printer_jobs.dispatch_next(
                partial(
                    get_provider_client, registry=app.state.printer_provider_registry
                )
            )
        )

        assert [reply.status_code for reply in replies] == [409, 409]
        assert replies[0].json()["detail"] == "start_unanswered"
        assert printer_boundary.commands == ["upload", "start"]

    def test_an_expired_send_that_fails_late_does_not_close_the_retry(
        self, target, client, auth_headers, app, printer_boundary
    ):
        printer, artifact = target
        uploading, fail_upload = Event(), Event()
        settled = []

        def hold_then_fail():
            uploading.set()
            assert fail_upload.wait(30)
            raise ProviderError("upload failed", code="printer_offline")

        printer_boundary.upload.append(hold_then_fail)
        with ThreadPoolExecutor(1) as pool:
            sending = pool.submit(
                copy_context().run,
                _post,
                client,
                auth_headers,
                printer.id,
                artifact.id,
                "send",
            )
            assert uploading.wait(30)
            with get_session_factory().scoped_session() as session:
                lease = session.exec(select(PrinterDispatchLease)).one()
                job_id = lease.job_id
                lease.acquired_at -= dispatch_leases.DISPATCH_LEASE_MAX_AGE
                session.commit()
            assert printer_jobs.reconcile_stranded_dispatches() == 1
            _fleet_post(
                client,
                auth_headers,
                f"/{job_id}/resolve-dispatch",
                {"resolution": "did_not_print"},
            )
            _fleet_post(client, auth_headers, f"/{job_id}/retry")

            def late_failure():
                fail_upload.set()
                settled.append(sending.result(30).status_code)
                settled.append(_lease_holders())

            printer_boundary.start.append(late_failure)
            asyncio.run(
                printer_jobs.dispatch_next(
                    partial(
                        get_provider_client,
                        registry=app.state.printer_provider_registry,
                    )
                )
            )

        assert settled == [502, [job_id]]
        with get_session_factory().scoped_session() as session:
            assert session.get_one(PrintJob, job_id).state == "started"
