"""The printer emulator misleads its caller only as a test asked it to.

A fault that also starts a print, or skips one, would make a journey about an
uncertain start pass for the wrong reason. The real Moonraker client drives each
reply over a loopback socket, because a lost reply only exists on a connection.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from printstash_core.printers.models import MoonrakerConfig
from printstash_core.printers.moonraker import MoonrakerClient, MoonrakerError
from printstash_core_testkit import mock_printer
from printstash_core_testkit.mock_printer import MockState, create_app
from printstash_core_testkit.printer_faults import (
    LATE_REPORTS,
    Report,
    ReportFault,
    ReportFeed,
    StartReply,
)
from printstash_core_testkit.server import start_server

UNKNOWN = "dispatch_outcome_unknown"
FILE = "part.gcode"


def _reports(count: int) -> list[Report]:
    return [
        ({"print_stats": {"state": str(number)}}, number) for number in range(count)
    ]


def _delivered(faults: set[ReportFault], reports: list[Report]) -> list[list[float]]:
    feed = ReportFeed(faults)
    return [[at for _, at in feed.deliver(report)] for report in reports]


class TestReportFeed:
    def test_delivers_each_report_once_by_default(self) -> None:
        assert _delivered(set(), _reports(3)) == [[0], [1], [2]]

    def test_repeats_each_report(self) -> None:
        assert _delivered({ReportFault.REPEATED}, _reports(2)) == [[0, 0], [1, 1]]

    def test_delivers_the_newer_report_of_a_pair_first(self) -> None:
        delivered = _delivered({ReportFault.OUT_OF_ORDER}, _reports(4))

        assert delivered == [[], [1, 0], [], [3, 2]]

    def test_holds_late_reports_for_a_fixed_number_of_pushes(self) -> None:
        delivered = _delivered({ReportFault.LATE}, _reports(LATE_REPORTS + 2))

        assert delivered == [[]] * LATE_REPORTS + [[0], [1]]

    def test_applies_every_fault_it_was_given(self) -> None:
        delivered = _delivered(set(ReportFault), _reports(LATE_REPORTS + 2))

        assert delivered == [[]] * (LATE_REPORTS + 1) + [[1, 1, 0, 0]]


@pytest.fixture
def emulator(request: pytest.FixtureRequest) -> Iterator[tuple[str, MockState]]:
    app, state = create_app(print_seconds=600, **request.param)
    server = start_server(app)
    try:
        yield server.base_url, state
    finally:
        server.stop()


def _start(url: str, *, timeout: float = 30.0) -> str:
    """What the real client concludes from one start command."""

    async def send() -> str:
        client = MoonrakerClient(MoonrakerConfig(base_url=url), timeout=timeout)
        try:
            receipt = await client.start(FILE)
        except MoonrakerError as error:
            return str(error)
        finally:
            await client.aclose()
        return str(receipt["result"])

    return asyncio.run(send())


class TestStartReply:
    @pytest.mark.parametrize("emulator", [{}], indirect=True)
    def test_acknowledges_a_start_by_default(self, emulator) -> None:
        url, state = emulator

        assert _start(url) == "ok"
        assert state.sim.filename == FILE

    @pytest.mark.parametrize(
        ("emulator", "started"),
        [
            ({"start_replies": [StartReply.LOST_AFTER_START]}, True),
            ({"start_replies": [StartReply.LOST_BEFORE_START]}, False),
        ],
        indirect=["emulator"],
    )
    def test_loses_the_reply_to_a_start(self, emulator, started) -> None:
        url, state = emulator

        assert _start(url) == UNKNOWN
        assert state.sim.is_active() is started

    @pytest.mark.parametrize(
        "emulator",
        [{"start_replies": [StartReply.REFUSED_AFTER_START]}],
        indirect=True,
    )
    def test_refuses_a_start_it_carried_out(self, emulator) -> None:
        url, state = emulator

        assert _start(url).startswith("moonraker 400")
        assert state.sim.is_active()

    @pytest.mark.parametrize(
        "emulator",
        [{"start_replies": [StartReply.LOST_BEFORE_START, StartReply.OK]}],
        indirect=True,
    )
    def test_spends_one_reply_per_start(self, emulator) -> None:
        url, state = emulator

        answers = [_start(url), _start(url)]
        state.pause()

        assert [*answers, _start(url)] == [UNKNOWN, "ok", "ok"]
        assert state.sim.is_active()

    @pytest.mark.parametrize(
        ("emulator", "timeout", "outcome"),
        [
            ({"start_replies": [StartReply.LATE], "late_start_s": 0.2}, 30.0, "ok"),
            ({"start_replies": [StartReply.LATE], "late_start_s": 1}, 0.2, UNKNOWN),
        ],
        ids=["within the timeout", "after the timeout"],
        indirect=["emulator"],
    )
    def test_answers_a_running_start_late(self, emulator, timeout, outcome) -> None:
        url, state = emulator

        assert _start(url, timeout=timeout) == outcome
        assert state.sim.is_active()


class TestReportedState:
    def test_misleads_only_the_subscriber(self, monkeypatch) -> None:
        monkeypatch.setattr(mock_printer, "PUSH_INTERVAL_S", 0.02)
        app, state = create_app(
            print_seconds=600, report_faults={ReportFault.OUT_OF_ORDER}
        )
        subscribe = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "printer.objects.subscribe",
            "params": {"objects": {"print_stats": ["state", "total_duration"]}},
        }
        with TestClient(app) as client, client.websocket_connect("/websocket") as ws:
            ws.send_text(json.dumps(subscribe))
            ws.receive_json()
            state.start(FILE)
            told = (ws.receive_json() for _ in range(9))
            reports = (
                one["params"][1]
                for one in told
                if one["method"] == "notify_status_update"
            )
            newer, older = next(reports), next(reports)
            asked = client.get("/printer/objects/query?print_stats").json()

        assert newer > older
        assert asked["result"]["status"]["print_stats"]["state"] == "printing"


class TestHistory:
    @pytest.mark.parametrize("keeps", [True, False])
    def test_names_the_last_run_only_when_the_printer_keeps_a_history(
        self, keeps
    ) -> None:
        app, state = create_app(print_seconds=600, keeps_history=keeps)
        server = start_server(app)
        client = MoonrakerClient(MoonrakerConfig(base_url=server.base_url))

        async def ask():
            try:
                return await client.last_run()
            finally:
                await client.aclose()

        try:
            state.start(FILE)
            state.sim.speed = float("inf")
            state.status()
            last = asyncio.run(ask())
        finally:
            server.stop()

        assert (last.state, last.filename) == ("complete", FILE)
        assert (last.run_id is not None, last.history_empty) == (keeps, False)

    @pytest.mark.parametrize("keeps", [True, False])
    def test_lists_the_component_with_its_answers(self, keeps) -> None:
        app, state = create_app(print_seconds=600, keeps_history=keeps)

        with TestClient(app) as client:
            state.start(FILE)
            info = client.get("/server/info").json()["result"]
            answers = {
                client.get(f"/server/history/{path}").status_code
                for path in ("list", "totals")
            }

        assert ("history" in info["components"]) is keeps
        assert answers == {200 if keeps else 404}
        assert (state.active_history_job() is not None) is keeps


class TestCommandLine:
    def test_passes_the_requested_faults_to_the_emulator(self, monkeypatch) -> None:
        served = {}
        monkeypatch.setattr("uvicorn.run", lambda *_args, **_options: None)
        monkeypatch.setattr(
            mock_printer,
            "create_app",
            lambda **options: (served.update(options), None),
        )
        arguments = [
            "--start-reply=lost-after-start",
            "--start-reply=ok",
            "--late-start-seconds=2",
            "--report-fault=late",
            "--report-fault=repeated",
            "--spool-grams=100",
            "--spool-grams=250",
            "--no-history",
        ]
        monkeypatch.setattr("sys.argv", ["mock_printer", *arguments])

        mock_printer.main()

        assert served["start_replies"] == [StartReply.LOST_AFTER_START, StartReply.OK]
        assert served["late_start_s"] == 2
        assert served["report_faults"] == [ReportFault.LATE, ReportFault.REPEATED]
        assert served["spool_grams"] == [100, 250]
        assert served["keeps_history"] is False


class TestInventory:
    def test_charges_only_the_spool_that_was_used(self) -> None:
        app, state = create_app(spool_grams=(100, 250))

        with TestClient(app) as client:
            client.put("/spoolman/api/v1/spool/2/use", json={"use_weight": 40})

        assert {
            number: (spool["remaining_weight"], spool["used_weight"])
            for number, spool in state.spools.items()
        } == {1: (100, 0), 2: (210, 40)}
