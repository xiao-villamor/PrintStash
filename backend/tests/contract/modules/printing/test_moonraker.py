"""Exercise Moonraker ownership evidence and print receipts over HTTP."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from printstash_core.printers import HistoryCursor, ProviderError
from printstash_core.printers.models import TemperatureSnapshot
from printstash_core.printers.moonraker_spoolman import (
    SpoolmanComponentAbsent,
    SpoolmanNativeStatus,
    SpoolmanUnavailable,
    SpoolmanUnavailableReason,
)
from printstash_core_testkit.mock_printer import ChamberSource

from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.printer_jobs import start_failure_code
from app.modules.printing.printer_provider import MoonrakerProvider
from tests.fakes.mock_printer import create_app
from tests.fakes.server import RunningServer, start_server

_INFO = "/server/info"
_STATUS = "/server/spoolman/status"
_IDENTITY = "/server/database/item"
_UUID = "bef9e5d5992a48ef893fab7b52095e13"
_INFO_ABSENT = {"components": ["database"], "failed_components": []}
_INFO_NATIVE = {"components": ["database", "spoolman"], "failed_components": []}
_NATIVE = {"spoolman_connected": True, "spool_id": 2, "pending_reports": []}
_QUEUED = [{"spool_id": 3, "filament_used": 10.5}]
_IDENTITY_RESULT = {"namespace": "moonraker", "key": "instance_id", "value": _UUID}


class FakeMoonraker:
    def __init__(self) -> None:
        self.api_key = "isolated-moonraker-test-key"
        self.responses: dict[str, tuple[int, Any]] = {
            _INFO: (200, {"result": _INFO_ABSENT}),
            _STATUS: (404, {"error": {"code": 404}}),
            _IDENTITY: (200, {"result": _IDENTITY_RESULT}),
        }
        self.delays: dict[str, float] = {}
        self.redirects: dict[str, str] = {}
        self.raw: dict[str, bytes] = {}
        self.paths: list[str] = []
        self.app = FastAPI()
        self.app.add_api_route("/{path:path}", self.read, methods=["GET"])

    async def read(self, request: Request) -> Response:
        path = request.url.path
        self.paths.append(path)
        if request.headers.get("X-Api-Key") != self.api_key:
            return JSONResponse({"error": {"code": 401}}, status_code=401)
        if path == _IDENTITY and dict(request.query_params) != {
            "namespace": "moonraker",
            "key": "instance_id",
        }:
            return JSONResponse({"error": {"code": 422}}, status_code=422)
        if delay := self.delays.get(path):
            await asyncio.sleep(delay)
        if destination := self.redirects.get(path):
            return RedirectResponse(destination)
        if raw := self.raw.get(path):
            return Response(raw, media_type="application/json")
        status, response = self.responses[path]
        return JSONResponse(response, status_code=status)


@pytest.fixture
def controller() -> Iterator[tuple[FakeMoonraker, RunningServer]]:
    fake = FakeMoonraker()
    running = start_server(fake.app)
    try:
        yield fake, running
    finally:
        running.stop()


class TestInspectSpoolman:
    @pytest.mark.asyncio
    async def test_confirms_absence_with_controller_identity(
        self,
        controller: tuple[FakeMoonraker, RunningServer],
    ) -> None:
        fake, server = controller

        observed = await MoonrakerProvider(
            server.base_url, fake.api_key
        ).inspect_spoolman()

        assert isinstance(observed, SpoolmanComponentAbsent)
        assert observed.instance_id == UUID(hex=_UUID)
        assert observed.observed_at.tzinfo is UTC
        assert fake.paths == [_INFO, _STATUS, _IDENTITY]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("connected", "active", "pending", "pending_ids"),
        [
            pytest.param(True, 2, [], frozenset(), id="active"),
            pytest.param(
                True, None, _QUEUED, frozenset({3}), id="inactive-with-pending"
            ),
            pytest.param(
                False, 2, _QUEUED, frozenset({3}), id="disconnected-with-pending"
            ),
            pytest.param(True, 3, [], frozenset(), id="alternate-spool"),
        ],
    )
    async def test_reads_native_tracking(
        self,
        controller: tuple[FakeMoonraker, RunningServer],
        connected: bool,
        active: int | None,
        pending: list[dict[str, Any]],
        pending_ids: frozenset[int],
    ) -> None:
        fake, server = controller
        fake.responses[_INFO] = (200, {"result": _INFO_NATIVE})
        fake.responses[_STATUS] = (
            200,
            {
                "result": {
                    "spoolman_connected": connected,
                    "spool_id": active,
                    "pending_reports": pending,
                }
            },
        )

        observed = await MoonrakerProvider(
            server.base_url, fake.api_key
        ).inspect_spoolman()

        assert isinstance(observed, SpoolmanNativeStatus)
        assert (
            observed.connected,
            observed.active_spool_id,
            observed.pending_spool_ids,
        ) == (
            connected,
            active,
            pending_ids,
        )
        assert _IDENTITY not in fake.paths

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("path", "response", "native", "reason"),
        [
            pytest.param(
                _INFO,
                (200, {"result": {**_INFO_NATIVE, "failed_components": ["spoolman"]}}),
                False,
                "component_failed",
                id="failed-component",
            ),
            pytest.param(
                _STATUS,
                (404, {"error": {}}),
                True,
                "inconsistent_component",
                id="listed-status-404",
            ),
            pytest.param(
                _STATUS,
                (200, {"result": _NATIVE}),
                False,
                "inconsistent_component",
                id="unlisted-status-200",
            ),
            pytest.param(
                _INFO, (401, {"error": {}}), False, "access_denied", id="info-401"
            ),
            pytest.param(
                _STATUS, (403, {"error": {}}), True, "access_denied", id="status-403"
            ),
            pytest.param(
                _STATUS, (503, {"error": {}}), False, "http_error", id="status-503"
            ),
            pytest.param(
                _IDENTITY,
                (404, {"error": {}}),
                False,
                "instance_identity_unavailable",
                id="identity-404",
            ),
            pytest.param(
                _IDENTITY,
                (200, {"result": {**_IDENTITY_RESULT, "value": "malformed"}}),
                False,
                "invalid_response",
                id="invalid-uuid",
            ),
            pytest.param(
                _INFO, (404, {"error": {}}), False, "http_error", id="info-404"
            ),
            pytest.param(
                _INFO,
                (200, {"result": {"components": [], "failed_components": []}}),
                False,
                "invalid_response",
                id="empty-components",
            ),
            pytest.param(
                _INFO,
                (
                    200,
                    {
                        "result": {
                            "components": ["database", "Spoolman"],
                            "failed_components": [],
                        }
                    },
                ),
                False,
                "inconsistent_component",
                id="case-variant-component",
            ),
            pytest.param(
                _INFO,
                (
                    200,
                    {
                        "result": {
                            "components": ["database"],
                            "failed_components": ["Spoolman"],
                        }
                    },
                ),
                False,
                "inconsistent_component",
                id="case-variant-failed-component",
            ),
            pytest.param(
                _INFO,
                (
                    200,
                    {
                        "result": {
                            "components": ["database"],
                            "failed_components": ["database"],
                        }
                    },
                ),
                False,
                "inconsistent_component",
                id="failed-core-component",
            ),
            pytest.param(
                _INFO,
                (200, {"result": {"components": []}}),
                False,
                "invalid_response",
                id="missing-failed-components",
            ),
            pytest.param(
                _INFO,
                (200, {"result": _INFO_ABSENT, "error": {}}),
                False,
                "invalid_response",
                id="embedded-error",
            ),
            pytest.param(
                _INFO, (200, [1]), False, "invalid_response", id="invalid-envelope"
            ),
            pytest.param(
                _STATUS,
                (200, {"result": {**_NATIVE, "spool_id": True}}),
                True,
                "invalid_response",
                id="boolean-spool-id",
            ),
            pytest.param(
                _STATUS,
                (
                    200,
                    {
                        "result": {
                            **_NATIVE,
                            "pending_reports": [{"spool_id": 2, "filament_used": -1}],
                        }
                    },
                ),
                True,
                "invalid_response",
                id="negative-pending-usage",
            ),
            pytest.param(
                _STATUS,
                (200, {"result": {**_NATIVE, "pending_reports": [{"spool_id": 2}]}}),
                True,
                "invalid_response",
                id="partial-pending-report",
            ),
        ],
    )
    async def test_refuses_unconfirmed_ownership(
        self,
        controller: tuple[FakeMoonraker, RunningServer],
        path: str,
        response: tuple[int, Any],
        native: bool,
        reason: str,
    ) -> None:
        fake, server = controller
        if native:
            fake.responses[_INFO] = (200, {"result": _INFO_NATIVE})
        fake.responses[path] = response

        observed = await MoonrakerProvider(
            server.base_url, fake.api_key
        ).inspect_spoolman()

        assert isinstance(observed, SpoolmanUnavailable)
        assert observed.reason is SpoolmanUnavailableReason(reason)

    @pytest.mark.asyncio
    async def test_bounds_the_read(
        self, controller: tuple[FakeMoonraker, RunningServer]
    ) -> None:
        fake, server = controller
        fake.delays.update({_INFO: 0.1, _STATUS: 0.1})
        client = MoonrakerClient(server.base_url, fake.api_key, timeout=0.15)

        observed = await client.inspect_spoolman()

        assert isinstance(observed, SpoolmanUnavailable)
        assert observed.reason is SpoolmanUnavailableReason.TIMEOUT

    @pytest.mark.asyncio
    async def test_reports_a_closed_transport(
        self,
        controller: tuple[FakeMoonraker, RunningServer],
    ) -> None:
        fake, server = controller
        server.stop()

        observed = await MoonrakerProvider(
            server.base_url, fake.api_key
        ).inspect_spoolman()

        assert isinstance(observed, SpoolmanUnavailable)
        assert observed.reason is SpoolmanUnavailableReason.TRANSPORT_ERROR

    @pytest.mark.asyncio
    async def test_rejects_non_json_inventory(
        self, controller: tuple[FakeMoonraker, RunningServer]
    ) -> None:
        fake, server = controller
        fake.raw[_INFO] = b"<html>not an inventory</html>"

        observed = await MoonrakerProvider(
            server.base_url, fake.api_key
        ).inspect_spoolman()

        assert isinstance(observed, SpoolmanUnavailable)
        assert observed.reason is SpoolmanUnavailableReason.INVALID_RESPONSE
        assert fake.paths == [_INFO]

    @pytest.mark.asyncio
    async def test_refuses_a_redirect_to_another_controller(
        self, controller: tuple[FakeMoonraker, RunningServer]
    ) -> None:
        fake, server = controller
        target = FakeMoonraker()
        target_server = start_server(target.app)
        fake.redirects[_STATUS] = target_server.base_url + _STATUS
        try:
            observed = await MoonrakerProvider(
                server.base_url, fake.api_key
            ).inspect_spoolman()
        finally:
            target_server.stop()

        assert isinstance(observed, SpoolmanUnavailable)
        assert observed.reason is SpoolmanUnavailableReason.HTTP_ERROR
        assert target.paths == []

    @pytest.mark.asyncio
    async def test_routes_each_read_with_its_own_credentials(
        self,
        controller: tuple[FakeMoonraker, RunningServer],
    ) -> None:
        absent, absent_server = controller
        native = FakeMoonraker()
        native.api_key = "isolated-other-controller-key"
        native.responses[_INFO] = (200, {"result": _INFO_NATIVE})
        native.responses[_STATUS] = (200, {"result": _NATIVE})
        native_server = start_server(native.app)
        try:
            separate = await asyncio.gather(
                MoonrakerProvider(
                    absent_server.base_url, absent.api_key
                ).inspect_spoolman(),
                MoonrakerProvider(
                    native_server.base_url, native.api_key
                ).inspect_spoolman(),
            )
            refused = await MoonrakerProvider(
                native_server.base_url, absent.api_key
            ).inspect_spoolman()
        finally:
            native_server.stop()

        assert isinstance(separate[0], SpoolmanComponentAbsent)
        assert isinstance(separate[1], SpoolmanNativeStatus)
        assert isinstance(refused, SpoolmanUnavailable)
        assert refused.reason is SpoolmanUnavailableReason.ACCESS_DENIED
        assert absent.paths == [_INFO, _STATUS, _IDENTITY]
        assert native.paths == [_INFO, _STATUS, _INFO]


class TestStartReceipt:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", ["error", "html", "truncated"])
    async def test_start_uncertainty_reaches_dispatch_classification(
        self, reply: str
    ) -> None:
        detail = "private-upstream-detail"
        starts: list[str] = []
        app = FastAPI()

        @app.post("/printer/print/start")
        async def pretend_to_accept(filename: str) -> Response:
            starts.append(filename)
            if reply == "truncated":
                return Response(detail, headers={"Content-Length": "128"})
            if reply == "error":
                return JSONResponse({"error": {"message": detail}})
            return Response(f"<html>{detail}</html>", media_type="text/html")

        server = start_server(app)
        try:
            provider = MoonrakerProvider(server.base_url)
            with pytest.raises(ProviderError) as failure:
                await provider.start("cube.gcode")
        finally:
            server.stop()

        assert starts == ["cube.gcode"]
        assert failure.value.code == "dispatch_outcome_unknown"
        assert start_failure_code(failure.value) == "dispatch_outcome_unknown"
        assert detail not in str(failure.value)


class TestPrintCommands:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", ["pause", "resume", "cancel"])
    async def test_a_macro_outlasts_the_ordinary_deadline(self, command: str) -> None:
        app, state = create_app(macro_seconds=0.6, print_seconds=60)
        state.start("existing.gcode")
        server = start_server(app)
        client = MoonrakerClient(server.base_url, timeout=0.3)
        try:
            running = asyncio.create_task(getattr(client, command)())
            async with asyncio.timeout(5):
                while not state.received:
                    await asyncio.sleep(0.01)
            with pytest.raises(MoonrakerError) as refusal:
                await getattr(client, command)()
            answer = await running
        finally:
            await client.aclose()
            server.stop()

        assert answer["result"] == "ok"
        assert getattr(refusal.value, "code", None) == "printer_command_in_progress"
        assert [entry["command"] for entry in state.received] == [command]


def _history_job(job_id: str, start: float) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "filename": "cube.gcode",
        "start_time": start,
        "status": "completed",
    }


class TestPrintHistory:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("identifier", ["000009", ""])
    async def test_advances_past_rounded_job_starts(self, identifier: str) -> None:
        app, state = create_app()
        state.history.extend(
            [
                _history_job("00000A", 1729928000.0),
                _history_job(identifier, 1729927669.6087022),
            ]
        )
        server = start_server(app)
        try:
            client = MoonrakerClient(server.base_url)
            cursor = HistoryCursor(None)
            first = await cursor.read(client, limit=1)
            second = await cursor.advance(first.runs).read(client, limit=1)
        finally:
            server.stop()

        assert [run.run_id for run in first.runs] == [identifier or None]
        assert [run.run_id for run in second.runs] == ["00000A"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("total", "expected"),
        [
            pytest.param(7.0, 7, id="sv06-ace"),
            pytest.param(1.0, 1, id="sv06-plus-ace"),
            pytest.param(0.0, 0, id="reset"),
            pytest.param(-1, None, id="invalid"),
        ],
    )
    async def test_reads_independent_history_total(
        self, total: float, expected: int | None
    ) -> None:
        app, state = create_app(history_total_jobs=total)
        state.history.extend(
            [
                _history_job("000009", 1729927669.6087022),
                _history_job("000008", 1729927000.0),
            ]
        )
        server = start_server(app)
        try:
            page = await MoonrakerClient(server.base_url).print_history(
                since=None, limit=10
            )
        finally:
            server.stop()

        assert [run.run_id for run in page.runs] == ["000008", "000009"]
        assert page.total_runs == expected

    @pytest.mark.asyncio
    async def test_keeps_distinct_jobs_at_the_cursor_precision(self) -> None:
        app, state = create_app()
        state.history.extend(
            [
                _history_job("00000B", 1729928000.0),
                _history_job("00000A", 1729927669.6087022),
                _history_job("000009", 1729927669.6087022),
                _history_job("000008", 1729927669.608702),
            ]
        )
        since = datetime.fromtimestamp(1729927669.608702, tz=UTC)
        server = start_server(app)
        try:
            page = await MoonrakerClient(server.base_url).print_history(
                since=since, limit=10
            )
        finally:
            server.stop()

        assert [run.run_id for run in page.runs] == ["000009", "00000A", "00000B"]
        assert page.runs[0].started_at == page.runs[1].started_at == since
        assert page.runs[2].started_at > since
        assert page.total_runs == 4


class TestEmulator:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("readings", "expected"),
        [
            pytest.param(
                {"temperature_sensor chamber": 31.5},
                TemperatureSnapshot(31.5),
                id="reading",
            ),
            pytest.param(
                {"temperature_sensor chamber": 0}, TemperatureSnapshot(0), id="zero"
            ),
            pytest.param(
                {"heater_generic chamber": 35.5}, TemperatureSnapshot(35.5), id="heater"
            ),
            pytest.param({}, None, id="no-sensor"),
        ],
    )
    async def test_polls_optional_chamber_temperature(
        self, readings: dict[ChamberSource, float], expected: TemperatureSnapshot | None
    ) -> None:
        app, state = create_app()
        state.chamber_temperatures.update(readings)
        server = start_server(app)
        try:
            snapshot = await MoonrakerClient(server.base_url).query_snapshot()
        finally:
            server.stop()

        assert snapshot.chamber == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "source",
        ["temperature_sensor chamber", "heater_generic chamber"],
        ids=["sensor", "heater"],
    )
    async def test_streams_chamber_temperature_changes(
        self, source: ChamberSource
    ) -> None:
        app, state = create_app()
        state.chamber_temperatures[source] = 31.5
        stop = asyncio.Event()
        readings: list[float] = []

        async def on_status(status: dict[str, Any]) -> None:
            readings.append(status[source]["temperature"])
            state.chamber_temperatures[source] = 0
            if readings[-1] == 0:
                stop.set()

        server = start_server(app)
        try:
            async with asyncio.timeout(5):
                await MoonrakerClient(server.base_url).subscribe_status(
                    on_status, stop_event=stop
                )
        finally:
            server.stop()

        assert readings[0] == 31.5
        assert readings[-1] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "native_spoolman", [True, False], ids=["default", "opt-out"]
    )
    async def test_opt_in_emulator_has_no_native_component(
        self, native_spoolman: bool
    ) -> None:
        options = {} if native_spoolman else {"native_spoolman": False}
        app, _ = create_app(**options, moonraker_instance_id=_UUID)
        server = start_server(app)
        try:
            observed = await MoonrakerProvider(server.base_url).inspect_spoolman()
            async with httpx.AsyncClient(base_url=server.base_url) as client:
                active_spool = await client.get("/server/spoolman/spool_id")
        finally:
            server.stop()

        if native_spoolman:
            assert isinstance(observed, SpoolmanNativeStatus)
            assert observed.active_spool_id is None
            assert active_spool.status_code == 200
        else:
            assert isinstance(observed, SpoolmanComponentAbsent)
            assert observed.instance_id == UUID(hex=_UUID)
            assert active_spool.status_code == 404

    @pytest.mark.asyncio
    async def test_opt_in_emulator_reports_one_run_identity(self) -> None:
        app, _ = create_app(
            native_spoolman=False, announce_history_start=True, print_seconds=1.5
        )
        server = start_server(app)
        idle = asyncio.Event()
        stop = asyncio.Event()
        stats: dict[str, Any] = {}
        snapshots: dict[str, tuple[str, float, str]] = {}

        async def on_status(status: dict[str, Any]) -> None:
            stats.update(status.get("print_stats", {}))
            phase = stats.get("state")
            if phase == "standby":
                idle.set()
            if phase in ("printing", "complete") and stats.get("run_id"):
                snapshots[phase] = (
                    stats["run_id"],
                    stats["run_started_at"],
                    stats["filename"],
                )
            if phase == "complete":
                stop.set()

        try:
            provider = MoonrakerClient(server.base_url)
            async with asyncio.timeout(6), asyncio.TaskGroup() as tasks:
                tasks.create_task(provider.subscribe_status(on_status, stop_event=stop))
                await idle.wait()
                await provider.start_print("ownership.gcode")
                await stop.wait()
        finally:
            server.stop()

        assert snapshots["printing"] == snapshots["complete"]
        assert snapshots["printing"][2] == "ownership.gcode"

    @pytest.mark.asyncio
    async def test_opt_in_emulator_can_drop_a_use_receipt(self) -> None:
        app, state = create_app(uncertain_spoolman_use=True)
        server = start_server(app)
        try:
            async with httpx.AsyncClient(base_url=server.base_url) as client:
                path = "/spoolman/api/v1/spool/1"
                receipt = await client.put(f"{path}/use", json={"use_weight": 12.5})
                current = await client.get(path)
        finally:
            server.stop()

        assert receipt.status_code == 503
        assert current.json()["remaining_weight"] == 987.5
        assert state.spoolman_use_count == 1
