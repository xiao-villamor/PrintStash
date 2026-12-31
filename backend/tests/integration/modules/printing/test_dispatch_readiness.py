"""One readiness decision for direct sends, remote starts and claimed queue jobs."""

from __future__ import annotations

import asyncio
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from printstash_core.printers import FileRefusal, LastRun
from sqlalchemy import delete
from sqlmodel import select

from app.db.models import (
    AnalyticsChange,
    File,
    LibraryRevision,
    Model,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import MONITORING_PROVIDERS
from app.modules.printing import printer_jobs
from app.modules.printing.printer_jobs import dispatch_next, drain_dispatch_queue
from app.modules.printing.printer_provider import (
    PROVIDERS,
    ProviderError,
    get_provider_client,
)
from app.modules.printing.unattributed import ensure_unattributed_artifact
from tests.factories import build_print_job


def _status(state):
    return {"result": {"status": {"print_stats": {"state": state}}}}


_DISPATCH_PROVIDERS = [p for p in PrinterProvider if p not in MONITORING_PROVIDERS]
_BUSY = ["printing", "paused", "cancelling", "attention", "busy"]
_NOT_READY = [
    pytest.param(_status("failed"), id="failed"),
    pytest.param(_status("unknown"), id="unknown"),
    pytest.param(_status(" idle "), id="padded"),
    pytest.param(_status(None), id="null-state"),
    pytest.param(_status(["ready"]), id="non-string-state"),
    pytest.param({}, id="missing-result"),
    pytest.param({**_status("ready"), "error": {"code": 1}}, id="conflicting-error"),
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

    async def upload_with_storage(_provider, local, remote):
        await calls.upload(local, remote)
        return "usb"

    monkeypatch.setattr(
        PROVIDERS[PrinterProvider.PRUSALINK], "upload_with_storage", upload_with_storage
    )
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


_REFUSING_BY_THEMSELVES = [PrinterProvider.PRUSALINK, PrinterProvider.OCTOPRINT]
_REPLACING = [PrinterProvider.MOONRAKER, PrinterProvider.ELEGOO_CENTAURI]
_NO_ANSWER = [
    pytest.param(ProviderError("no answer", code="provider_timeout"), id="error"),
    pytest.param(TimeoutError(), id="timeout"),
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


def _drain(app):
    builder = partial(get_provider_client, registry=app.state.printer_provider_registry)
    return asyncio.run(drain_dispatch_queue(builder, budget_seconds=30))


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


def _before_recording(route, provider=PrinterProvider.BAMBU_LAN):
    """A start of a file on the printer also asks before it writes anything."""
    return [_question(provider)] if route == "start" else []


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
        assert _calls(commands) == [
            *_before_recording(route),
            "query_status",
            *expected,
        ]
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

        assert _calls(commands) == [
            *_before_recording(route),
            "query_status",
            *expected,
        ]
        before = db_session.exec(select(PrintJob.last_run_before_start)).one()
        assert (before["state"], before["filename"]) == ("complete", "earlier.gcode")

    @pytest.mark.parametrize("provider", _ASKED_AGAIN)
    @pytest.mark.parametrize(("route", "expected"), _COMMANDS)
    def test_asks_again_right_before_the_start(
        self, commands, deliver, db_session, provider, route, expected
    ):
        question = _question(provider)
        first = _before_recording(route, provider)
        _answer(commands, provider, *["standby"] * len(first + expected))

        response = deliver(route, provider)

        assert response.is_success, response.text
        assert _calls(commands) == first + [
            call for command in expected for call in (question, command)
        ]
        assert db_session.exec(select(PrintJob.state)).one() == PrintJobState.STARTED
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", _REFUSING_BY_THEMSELVES)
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

    @pytest.mark.parametrize("provider", _REPLACING)
    @pytest.mark.parametrize("route", ["send", "start"])
    @pytest.mark.parametrize("silence", _NO_ANSWER)
    def test_http_refuses_without_an_answer_where_a_start_replaces_a_print(
        self, commands, deliver, db_session, provider, route, silence
    ):
        getattr(commands, _question(provider)).side_effect = silence

        response = deliver(route, provider)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "printer_did_not_answer",
        )
        assert _calls(commands) == [_question(provider)]
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", _REPLACING)
    def test_queue_waits_for_an_answer_where_a_start_replaces_a_print(
        self, commands, deliver, db_session, app, provider
    ):
        question = getattr(commands, _question(provider))
        question.side_effect = ProviderError("no answer", code="provider_timeout")

        job_id = deliver("queue", provider, waits=True).json()["id"]

        waiting = db_session.exec(select(PrintJob)).one()
        assert (waiting.state, waiting.error, waiting.blocked_reason) == (
            PrintJobState.QUEUED,
            None,
            "printer_did_not_answer",
        )
        assert _calls(commands) == [_question(provider)]

        _answer(commands, provider, "standby", "standby")
        assert _dispatch_next(app) == job_id

    @pytest.mark.parametrize("refusal", FileRefusal)
    @pytest.mark.parametrize("route", ["send", "start"])
    def test_http_says_why_the_printer_could_not_find_the_file(
        self, commands, deliver, db_session, refusal, route
    ):
        commands.start.side_effect = ProviderError(refusal, code=refusal)
        commands.query_status.return_value = _status("standby")

        response = deliver(route, PrinterProvider.ELEGOO_CENTAURI)

        assert (response.status_code, response.json()["detail"]) == (409, refusal)
        job = db_session.exec(select(PrintJob)).one()
        assert (job.state, job.error) == (PrintJobState.FAILED, refusal)
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("refusal", FileRefusal)
    def test_queue_frees_a_printer_that_could_not_find_the_file(
        self, commands, deliver, db_session, refusal
    ):
        commands.start.side_effect = ProviderError(refusal, code=refusal)
        commands.query_status.return_value = _status("standby")

        deliver("queue", PrinterProvider.ELEGOO_CENTAURI)

        job = db_session.exec(select(PrintJob)).one()
        assert (job.state, job.error, job.retryable) == (
            PrintJobState.FAILED,
            refusal,
            True,
        )
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize(
        "provider", sorted(MONITORING_PROVIDERS), ids=lambda p: p.value
    )
    @pytest.mark.parametrize("route", ["send", "start"])
    def test_refuses_monitor_dispatch_before_readiness(
        self, commands, deliver, db_session, provider, route
    ) -> None:
        response = deliver(route, provider)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "operation_not_supported_for_provider",
        )
        assert _calls(commands) == []
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", _DISPATCH_PROVIDERS)
    @pytest.mark.parametrize("route", ["send", "start"])
    def test_http_keeps_the_failure_of_an_unreadable_answer(
        self, commands, deliver, db_session, provider, route
    ):
        getattr(commands, _question(provider)).side_effect = AttributeError("get")

        response = deliver(route, provider)

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "provider_error",
        )
        assert _calls(commands) == [
            *_before_recording(route, provider),
            _question(provider),
        ]
        job = db_session.exec(select(PrintJob)).one()
        assert (job.state, job.error) == (PrintJobState.FAILED, "provider_error")
        assert job.start_requested_at is None
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize("provider", _DISPATCH_PROVIDERS)
    def test_queue_waits_for_a_readable_answer(
        self, commands, deliver, db_session, provider
    ):
        getattr(commands, _question(provider)).side_effect = AttributeError("get")

        deliver("queue", provider, waits=True)

        waiting = db_session.exec(select(PrintJob)).one()
        assert (waiting.state, waiting.blocked_reason) == (
            PrintJobState.QUEUED,
            "printer_did_not_answer",
        )
        assert _calls(commands) == [_question(provider)]

    @pytest.mark.parametrize("provider", _DISPATCH_PROVIDERS)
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

    @pytest.mark.parametrize("provider", _DISPATCH_PROVIDERS)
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
    def test_queue_waits_for_a_printer_that_is_not_ready(
        self, commands, deliver, db_session, report
    ):
        commands.query_status.return_value = report

        deliver("queue", waits=True)

        assert _calls(commands) == ["query_status"]
        waiting = db_session.exec(select(PrintJob)).one()
        assert (waiting.state, waiting.error, waiting.blocked_reason) == (
            PrintJobState.QUEUED,
            None,
            "printer_not_ready",
        )
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    def test_a_state_nobody_knows_fails_no_queued_job(
        self, commands, db_session, make_printer, make_print_job, a_gcode_artifact, app
    ):
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        artifact = a_gcode_artifact()
        for position in range(5):
            make_print_job(
                artifact,
                printer=printer,
                state=PrintJobState.QUEUED,
                queue_position=position,
            )
        _answer(commands, PrinterProvider.MOONRAKER, "unknown")

        assert _drain(app) == 0

        assert _calls(commands) == ["last_run"]
        waiting = db_session.exec(select(PrintJob)).all()
        assert [(job.state, job.blocked_reason) for job in waiting] == [
            (PrintJobState.QUEUED, "printer_not_ready")
        ] * 5

    def test_queue_preserves_upstream_failure(self, commands, deliver, db_session):
        commands.query_status.side_effect = ProviderError(
            "unavailable", code="printer_offline"
        )

        deliver("queue")

        assert _calls(commands) == ["query_status"]
        _assert_queue_failure(db_session, "printer_offline")

    def test_queue_asks_again_on_the_next_pass(
        self, commands, deliver, db_session, app
    ):
        commands.query_status.side_effect = [{}, _status("ready")]
        job_id = deliver("queue", waits=True).json()["id"]

        assert _dispatch_next(app) == job_id

        assert _calls(commands) == ["query_status", "query_status", "upload", "start"]
        started = db_session.exec(select(PrintJob)).one()
        assert (started.state, started.blocked_reason) == (PrintJobState.STARTED, None)
        assert db_session.exec(select(PrinterDispatchLease)).all() == []


class _Farm:
    """Printers that take five seconds not to answer, on a clock of their own.

    A pass lasts thirty seconds, so it has time for six of them.
    """

    SILENCE_SECONDS = 5.0

    def __init__(
        self, app, printers: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch = monkeypatch
        self._build = partial(
            get_provider_client, registry=app.state.printer_provider_registry
        )
        self.printers = printers
        self.silent = set(printers)
        self.asked = []
        self.started = []
        self.now = 0.0

    def _client(self, printer):
        client = self._build(printer)
        printer_id = printer.id

        async def last_run():
            if printer_id in self.silent:
                self.asked.append(printer_id)
                self.now += self.SILENCE_SECONDS
                raise ProviderError("no answer", code="provider_timeout")
            return LastRun("standby", None)

        async def start(*_args, **_kwargs):
            self.started.append(printer_id)
            return {}

        self._patch.setattr(client, "last_run", last_run)
        self._patch.setattr(client, "upload", AsyncMock(return_value={}))
        self._patch.setattr(client, "start", start)
        return client

    def work_pass(self):
        self.asked = []
        return asyncio.run(drain_dispatch_queue(self._client, budget_seconds=30))


@pytest.mark.usefixtures("threaded_hub_db")
class TestSilentPrinters:
    """A pass has time for six silent printers, and there are more of them."""

    @pytest.fixture
    def farm(self, app, make_printer, monkeypatch):
        def build(count):
            printers = [
                make_printer(
                    provider=PrinterProvider.MOONRAKER,
                    name=f"Voron {number}",
                    moonraker_url=f"http://voron-{number}",
                ).id
                for number in range(count)
            ]
            farm = _Farm(app, printers, monkeypatch)
            monkeypatch.setattr(
                printer_jobs, "time", SimpleNamespace(monotonic=lambda: farm.now)
            )
            return farm

        monkeypatch.setattr(
            printer_jobs, "scheduler_status", printer_jobs.FleetSchedulerStatus()
        )
        return build

    @pytest.fixture
    def queue(self, client, auth_headers, stored, db_session):
        artifact = stored("dispatch.gcode", b"G28\n")

        def submit(printer_id):
            """A job that already waited for its printer, as in a busy farm."""
            response = client.post(
                "/api/v1/fleet/queue",
                headers=auth_headers,
                json={
                    "file_id": artifact.id,
                    "strategy": "manual",
                    "printer_id": printer_id,
                },
            )
            assert response.status_code == 201, response.text
            job = db_session.get(PrintJob, response.json()["id"])
            job.blocked_reason = "printer_unavailable"
            db_session.add(job)
            db_session.commit()
            return job.id

        return submit

    @pytest.mark.parametrize(("silent", "passes"), [(7, 2), (20, 4)])
    def test_a_free_printer_starts_once_the_others_had_their_turn(
        self, farm, queue, silent, passes
    ):
        farm = farm(silent + 1)
        free = farm.printers[-1]
        farm.silent.discard(free)
        for printer_id in farm.printers:
            queue(printer_id)

        assert sum(farm.work_pass() for _ in range(passes)) == 1
        assert farm.started == [free]

    def test_every_printer_is_asked_before_one_is_asked_again(self, farm, queue):
        farm = farm(8)
        for printer_id in farm.printers:
            queue(printer_id)
        asked = []

        for _ in range(4):
            farm.work_pass()
            asked += farm.asked

        assert asked == farm.printers * 3

    def test_the_first_job_of_a_printer_that_answers_again_starts_first(
        self, farm, queue, db_session
    ):
        farm = farm(8)
        jobs = {printer_id: queue(printer_id) for printer_id in farm.printers}
        first = farm.printers[0]
        later = queue(first)
        farm.work_pass()
        farm.silent.discard(first)

        farm.work_pass()

        db_session.expire_all()
        assert farm.started == [first]
        assert db_session.get(PrintJob, jobs[first]).state == PrintJobState.STARTED
        assert db_session.get(PrintJob, later).state == PrintJobState.QUEUED

    def test_a_pass_with_time_for_everyone_remembers_nobody(self, farm, queue):
        farm = farm(2)
        for printer_id in farm.printers:
            queue(printer_id)

        assert farm.work_pass() == 0

        assert farm.asked == farm.printers
        assert printer_jobs.scheduler_status.waiting == {}


_VAULT = (AnalyticsChange, File, LibraryRevision, Model, PrintJob, PrinterDispatchLease)


class TestStartOfAFileOnlyThePrinterHas:
    """Such a job stands on an internal placeholder Model and file."""

    @pytest.fixture(autouse=True)
    def without_placeholder(self, db_session):
        """Begin as an installation that never recorded such a print."""
        db_session.exec(delete(File))
        db_session.exec(delete(Model))
        db_session.commit()

    @pytest.fixture
    def start(self, client, auth_headers, make_printer):
        printer = make_printer(provider=PrinterProvider.MOONRAKER)

        def submit():
            return client.post(
                f"/api/v1/printers/{printer.id}/start",
                headers=auth_headers,
                json={"remote_filename": "only-on-the-printer.gcode"},
            )

        return submit

    @pytest.fixture
    def vault(self, db_session):
        """Every row the placeholder or its job could leave behind."""

        def read():
            db_session.expire_all()
            return [
                [row.model_dump() for row in db_session.exec(select(table)).all()]
                for table in _VAULT
            ]

        return read

    @pytest.mark.parametrize("state", _BUSY)
    def test_a_refusal_leaves_the_vault_as_it_was(self, start, vault, commands, state):
        _answer(commands, PrinterProvider.MOONRAKER, state)
        before = vault()

        response = start()

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "printer_busy",
        )
        assert vault() == before

    @pytest.mark.parametrize("failure", _NO_ANSWER)
    def test_no_answer_leaves_the_vault_as_it_was(
        self, start, vault, commands, failure
    ):
        commands.last_run.side_effect = failure
        before = vault()

        response = start()

        assert response.json()["detail"] == "printer_did_not_answer"
        assert vault() == before

    def test_a_refusal_of_a_library_file_leaves_the_vault_as_it_was(
        self, client, auth_headers, make_printer, stored, vault, commands
    ):
        artifact = stored("known.gcode", b"G28\n")
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        _answer(commands, PrinterProvider.MOONRAKER, "paused")
        before = vault()

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": "known.gcode", "file_id": artifact.id},
        )

        assert response.json()["detail"] == "printer_busy"
        assert vault() == before

    def test_a_transport_error_leaves_the_vault_as_it_was(
        self, client, auth_headers, make_printer, vault, commands
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        commands.query_status.side_effect = ProviderError(
            "unreachable", code="printer_unreachable"
        )
        before = vault()

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": "only-on-the-printer.gcode"},
        )

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "printer_unreachable",
        )
        assert vault() == before

    def test_the_deciding_answer_is_given_under_the_lease(
        self, start, commands, db_session
    ):
        held = []

        async def last_run():
            held.append(len(db_session.exec(select(PrinterDispatchLease)).all()))
            return LastRun("standby", None)

        commands.last_run.side_effect = last_run

        assert start().status_code == 200
        assert held[-1] == 1

    def test_a_print_begun_between_the_answers_leaves_no_placeholder(
        self, start, commands, db_session
    ):
        _answer(commands, PrinterProvider.MOONRAKER, "standby", "printing")

        assert start().json()["detail"] == "printer_busy"

        for table in (Model, File, PrintJob, PrinterDispatchLease):
            assert db_session.exec(select(table)).all() == []
        commands.start.assert_not_called()

    def test_a_refusal_keeps_the_placeholder_another_job_uses(
        self, start, commands, db_session, make_printer
    ):
        other = make_printer(provider=PrinterProvider.MOONRAKER)
        answers = iter(["standby", "printing"])

        async def last_run():
            state = next(answers)
            if state == "printing":
                file_id, model_id = ensure_unattributed_artifact(db_session)
                build_print_job(
                    db_session,
                    db_session.get_one(File, file_id),
                    printer=other,
                    source="external",
                )
            return LastRun(state, None)

        commands.last_run.side_effect = last_run

        assert start().json()["detail"] == "printer_busy"

        (job,) = db_session.exec(select(PrintJob)).all()
        assert job.printer_id == other.id
        assert db_session.get(File, job.file_id) is not None
        assert db_session.get(Model, job.model_id) is not None

    def test_a_refusal_keeps_a_placeholder_that_was_already_there(
        self, start, commands, db_session
    ):
        placeholder = ensure_unattributed_artifact(db_session)
        db_session.commit()
        _answer(commands, PrinterProvider.MOONRAKER, "paused")

        assert start().json()["detail"] == "printer_busy"

        (file,) = db_session.exec(select(File)).all()
        assert (file.id, file.model_id) == placeholder
        assert db_session.exec(select(PrintJob)).all() == []

    def test_an_unreadable_answer_keeps_its_failed_job(
        self, start, commands, db_session
    ):
        commands.last_run.side_effect = AttributeError("not an object")

        assert start().status_code == 502

        (job,) = db_session.exec(select(PrintJob)).all()
        assert (job.state, job.error) == (PrintJobState.FAILED, "provider_error")
