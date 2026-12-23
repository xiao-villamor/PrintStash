"""One readiness decision for direct sends, remote starts and claimed queue jobs."""

from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest
from printstash_core.printers import LastRun
from sqlmodel import select

from app.db.models import PrinterDispatchLease, PrinterProvider, PrintJob, PrintJobState
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    PROVIDERS,
    ProviderError,
    get_provider_client,
)


def _status(state):
    return {"result": {"status": {"print_stats": {"state": state}}}}


_BUSY = ["printing", "paused"]
_NOT_READY = [
    pytest.param(_status("failed"), id="failed"),
    pytest.param(_status("unknown"), id="unknown"),
    pytest.param(_status(" idle "), id="padded"),
    pytest.param(_status(None), id="null-state"),
    pytest.param(_status(["ready"]), id="non-string-state"),
    pytest.param({}, id="missing-result"),
    pytest.param(
        {"result": {"status": None}, "print_stats": {"state": "ready"}},
        id="invalid-envelope",
    ),
    pytest.param(
        {"result": {"status": {"webhooks": {"state": "ready"}}}}, id="webhooks-only"
    ),
    pytest.param({"print_stats": {"state": "ready"}}, id="bare-report"),
]

_COMMANDS = [
    pytest.param("send", ["upload", "start"], id="send"),
    pytest.param("start", ["start"], id="remote"),
    pytest.param("queue", ["upload", "start"], id="queue"),
]


@pytest.fixture
def commands(monkeypatch):
    """Observe commands at the provider boundary, leaving real capabilities in place."""
    calls = Mock()
    for method in ("query_status", "upload", "start"):
        command = AsyncMock(return_value={})
        calls.attach_mock(command, method)
        for provider in PROVIDERS.values():
            monkeypatch.setattr(provider, method, command)
    last_run = AsyncMock(return_value=LastRun(state="standby", filename=None))
    calls.attach_mock(last_run, "last_run")
    monkeypatch.setattr(PROVIDERS[PrinterProvider.MOONRAKER], "last_run", last_run)
    return calls


_ASKED_AGAIN = [
    PrinterProvider.PRUSALINK,
    PrinterProvider.OCTOPRINT,
    PrinterProvider.ELEGOO_CENTAURI,
    PrinterProvider.MOONRAKER,
]


def _question(provider):
    return "last_run" if provider is PrinterProvider.MOONRAKER else "query_status"


def _answer(commands, provider, *states):
    if provider is PrinterProvider.MOONRAKER:
        commands.last_run.side_effect = [LastRun(state, None) for state in states]
    else:
        commands.query_status.side_effect = [_status(state) for state in states]


def _dispatch_next(app):
    builder = partial(get_provider_client, registry=app.state.printer_provider_registry)
    return asyncio.run(dispatch_next(builder))


@pytest.fixture
def deliver(client, app, auth_headers, make_printer, stored):
    artifact = stored("dispatch.gcode", b"G28\n")

    def submit(route, provider=PrinterProvider.BAMBU_LAN, *, waits=False):
        printer = make_printer(provider=provider)
        if route == "queue":
            response = client.post(
                "/api/v1/fleet/queue",
                headers=auth_headers,
                json={
                    "file_id": artifact.id,
                    "strategy": "manual",
                    "printer_id": printer.id,
                },
            )
            assert response.status_code == 201, response.text
            assert _dispatch_next(app) == (None if waits else response.json()["id"])
            return response
        payload = (
            {"start_print": route == "send"}
            if route != "start"
            else {"remote_filename": "dispatch.gcode"}
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/{'start' if route == 'start' else 'send'}",
            headers=auth_headers,
            json={"file_id": artifact.id, **payload},
        )
        return response

    return submit


def _calls(commands):
    return [method for method, _, _ in commands.method_calls]


def _assert_queue_failure(session, code):
    job = session.exec(select(PrintJob)).one()
    assert job.state == PrintJobState.FAILED
    assert job.error == code
    assert job.retryable
    assert job.start_requested_at is None
    assert session.exec(select(PrinterDispatchLease)).all() == []


@pytest.mark.usefixtures("threaded_hub_db")
class TestDispatchReadiness:
    @pytest.mark.parametrize(("route", "expected"), _COMMANDS)
    @pytest.mark.parametrize(
        "state", ["standby", "READY", "Idle", "complete", "cancelled", "error"]
    )
    def test_checks_once_before_dispatch(
        self, commands, deliver, db_session, route, expected, state
    ):
        commands.query_status.return_value = _status(state)

        response = deliver(route)

        assert response.is_success, response.text
        assert _calls(commands) == ["query_status", *expected]
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize(("route", "expected"), _COMMANDS)
    def test_keeps_the_run_the_readiness_answer_showed(
        self, commands, deliver, db_session, route, expected
    ):
        report = _status("complete")
        report["result"]["status"]["print_stats"]["filename"] = "earlier.gcode"
        commands.query_status.return_value = report

        deliver(route)

        assert _calls(commands) == ["query_status", *expected]
        before = db_session.exec(select(PrintJob.last_run_before_start)).one()
        assert (before["state"], before["filename"]) == ("complete", "earlier.gcode")

    @pytest.mark.parametrize("provider", _ASKED_AGAIN)
    @pytest.mark.parametrize(("route", "expected"), _COMMANDS)
    def test_asks_again_right_before_the_start(
        self, commands, deliver, db_session, provider, route, expected
    ):
        question = _question(provider)
        _answer(commands, provider, *["standby"] * len(expected))

        response = deliver(route, provider)

        assert response.is_success, response.text
        assert _calls(commands) == [
            call for command in expected for call in (question, command)
        ]
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", _ASKED_AGAIN)
    @pytest.mark.parametrize(("route", "expected"), _COMMANDS)
    def test_an_unanswered_question_still_starts(
        self, commands, deliver, db_session, provider, route, expected
    ):
        """What ``docs/provider-support.md`` promises for these providers."""
        question = getattr(commands, _question(provider))
        question.side_effect = ProviderError("no answer", code="provider_timeout")

        response = deliver(route, provider)

        assert response.is_success, response.text
        assert _calls(commands)[-1] == "start"
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED

    @pytest.mark.parametrize("provider", list(PrinterProvider))
    @pytest.mark.parametrize("route", ["send", "start"])
    @pytest.mark.parametrize("state", _BUSY)
    def test_http_refuses_a_busy_printer(
        self, commands, deliver, db_session, provider, route, state
    ):
        _answer(commands, provider, state)

        response = deliver(route, provider)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "printer_busy",
        )
        assert _calls(commands) == [_question(provider)]
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", list(PrinterProvider))
    @pytest.mark.parametrize("state", _BUSY)
    def test_queue_waits_for_a_busy_printer(
        self, commands, deliver, db_session, app, provider, state
    ):
        _answer(commands, provider, state, "standby", "standby")

        job_id = deliver("queue", provider, waits=True).json()["id"]

        waiting = db_session.exec(select(PrintJob)).one()
        assert (waiting.state, waiting.error, waiting.finished_at) == (
            PrintJobState.QUEUED,
            None,
            None,
        )
        assert waiting.start_requested_at is None
        assert _calls(commands) == [_question(provider)]
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

        assert _dispatch_next(app) == job_id
        db_session.expire_all()
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED

    @pytest.mark.parametrize("provider", _ASKED_AGAIN)
    @pytest.mark.parametrize("route", ["send", "start"])
    def test_http_refuses_a_state_it_does_not_know(
        self, commands, deliver, db_session, provider, route
    ):
        _answer(commands, provider, "unknown")

        response = deliver(route, provider)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "printer_not_ready",
        )
        assert _calls(commands) == [_question(provider)]
        assert db_session.exec(select(PrintJob)).all() == []

    @pytest.mark.parametrize("provider", _ASKED_AGAIN)
    def test_an_upload_alone_asks_nothing(
        self, commands, deliver, db_session, provider
    ):
        _answer(commands, provider, "paused")

        response = deliver("upload", provider)

        assert response.is_success, response.text
        assert _calls(commands) == ["upload"]
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.COMPLETED

    @pytest.mark.parametrize("route", ["send", "start"])
    @pytest.mark.parametrize("report", _NOT_READY)
    def test_http_refuses_an_unready_report(
        self, commands, deliver, db_session, route, report
    ):
        commands.query_status.return_value = report

        response = deliver(route)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "printer_not_ready"
        assert _calls(commands) == ["query_status"]
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("route", ["send", "start"])
    @pytest.mark.parametrize("code", ["printer_offline", "printer_not_ready"])
    def test_http_preserves_upstream_failure(
        self, commands, deliver, db_session, route, code
    ):
        commands.query_status.side_effect = ProviderError("unavailable", code=code)

        response = deliver(route)

        assert response.status_code == 502, response.text
        assert response.json()["detail"] == code
        assert _calls(commands) == ["query_status"]
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("report", _NOT_READY)
    def test_queue_records_a_readiness_refusal(
        self, commands, deliver, db_session, report
    ):
        commands.query_status.return_value = report

        deliver("queue")

        assert _calls(commands) == ["query_status"]
        _assert_queue_failure(db_session, "printer_not_ready")

    def test_queue_preserves_upstream_failure(self, commands, deliver, db_session):
        commands.query_status.side_effect = ProviderError(
            "unavailable", code="printer_offline"
        )

        deliver("queue")

        assert _calls(commands) == ["query_status"]
        _assert_queue_failure(db_session, "printer_offline")

    def test_queue_rechecks_readiness_on_retry(
        self, commands, deliver, db_session, client, auth_headers, app
    ):
        commands.query_status.side_effect = [{}, _status("ready")]
        job_id = deliver("queue").json()["id"]
        _assert_queue_failure(db_session, "printer_not_ready")

        retry = client.post(f"/api/v1/fleet/queue/{job_id}/retry", headers=auth_headers)

        assert retry.status_code == 200, retry.text
        assert _dispatch_next(app) == job_id
        assert _calls(commands) == ["query_status", "query_status", "upload", "start"]
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
