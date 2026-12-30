"""UltiMaker polls must expose only verified job facts from two local GETs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest

from printstash_core.printers import HistoryCursor, RunOutcome
from printstash_core.printers.models import (
    Capability,
    DuetConfig,
    ProviderError,
    TemperatureSnapshot,
    UltiMakerConfig,
)
from printstash_core.printers.ultimaker import UltiMakerClient, ultimaker_address

BASE = "https://ultimaker.test:8443"
PRINTER = "/api/v1/printer"
JOB = "/api/v1/print_job"
PAUSE_SOURCE = f"{JOB}/pause_source"
RUN = "9806a3b2-e927-4324-9574-7898a65434cc"


class Wire:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: dict[str, httpx.Response | httpx.HTTPError] = {
            PRINTER: httpx.Response(
                200,
                json={"status": "printing", "serial": "private", "camera": "private"},
            ),
            JOB: httpx.Response(
                200,
                json={
                    "state": "printing",
                    "uuid": RUN,
                    "name": "part.gcode",
                    "time_elapsed": 84,
                    "time_total": 240,
                    "progress": 0.3,
                    "result": "",
                    "source_user": "private",
                    "source": "private",
                    "source_application": "private",
                    "material": 50,
                },
            ),
            PAUSE_SOURCE: httpx.Response(404),
        }

    def get(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses[request.url.path]
        if isinstance(response, httpx.HTTPError):
            raise response
        return response

    def client(self, url: str = BASE) -> UltiMakerClient:
        return UltiMakerClient.from_config(
            UltiMakerConfig(url), transport=httpx.MockTransport(self.get), timeout=3.5
        )


@pytest.mark.asyncio
class TestUltiMakerClient:
    async def test_reads_only_status(self, caplog: pytest.LogCaptureFixture) -> None:
        wire = Wire()
        client = wire.client()
        with caplog.at_level(logging.INFO):
            snapshot = await client.query_snapshot()

        assert client.config == UltiMakerConfig(BASE)
        assert client.capabilities.supported == {
            Capability.LIVE_STATUS,
            Capability.PRINT_HISTORY,
        }
        assert [(r.method, str(r.url)) for r in wire.requests] == [
            ("GET", BASE + PRINTER),
            ("GET", BASE + JOB),
        ]
        for request in wire.requests:
            assert request.extensions["timeout"] == httpx.Timeout(3.5).as_dict()
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
        assert snapshot.state == "printing"
        assert snapshot.filename == "part.gcode"
        assert snapshot.print.run_id == RUN
        assert snapshot.progress == 0.3
        assert snapshot.print.total_duration == 84
        assert snapshot.print.print_duration is snapshot.print.remaining_minutes is None
        assert snapshot.print.filament_used is snapshot.print.slicer_filament_g is None
        assert "private" not in repr(snapshot.raw_payload)
        assert "private" not in caplog.text
        assert BASE not in caplog.text

    @pytest.mark.parametrize(
        "url",
        ["http://localhost", BASE, "https://[::1]:8443/"],
        ids=["dns", "tls", "ipv6"],
    )
    async def test_accepts_origin(self, url: str) -> None:
        assert ultimaker_address(url) == httpx.URL(url)

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://um",
            "http://name:private@um",
            BASE + "/admin",
            BASE + "?",
            BASE + "#private",
            "http://um:0",
        ],
        ids=["scheme", "userinfo", "path", "query", "fragment", "port"],
    )
    async def test_rejects_invalid_origin(self, url: str) -> None:
        wire = Wire()
        with pytest.raises(ValueError):
            ultimaker_address(url)
        with pytest.raises(ProviderError) as caught:
            await wire.client(url).query_status()
        assert caught.value.code == "provider_transport_error"
        assert not wire.requests
        assert "private" not in str(caught.value)

    @pytest.mark.parametrize(
        "path,failure,code",
        [
            (PRINTER, 404, "provider_endpoint_not_supported"),
            (PRINTER, 401, "provider_authentication_failed"),
            (JOB, 403, "provider_authentication_failed"),
            (PRINTER, 302, "provider_transport_error"),
            (JOB, 307, "provider_transport_error"),
            (JOB, 503, "provider_transport_error"),
            (JOB, 204, "provider_invalid_response"),
            (JOB, httpx.ReadTimeout("private"), "provider_timeout"),
            (PRINTER, httpx.ConnectError("private"), "provider_transport_error"),
        ],
        ids=[
            "missing",
            "auth",
            "denied",
            "redirect",
            "job-redirect",
            "unavailable",
            "no-content",
            "timeout",
            "connection",
        ],
    )
    async def test_classifies_failure(
        self, path: str, failure: int | httpx.HTTPError, code: str
    ) -> None:
        wire = Wire()
        wire.responses[path] = (
            httpx.Response(
                failure, headers={"Location": "https://private.test/"}, text="private"
            )
            if isinstance(failure, int)
            else failure
        )
        with pytest.raises(ProviderError) as caught:
            await wire.client().query_snapshot()
        assert caught.value.code == code
        assert "private" not in str(caught.value)
        assert [r.url.path for r in wire.requests] == (
            [PRINTER] if path == PRINTER else [PRINTER, JOB]
        )

    @pytest.mark.parametrize(
        "path,body",
        [
            (PRINTER, b"not-json"),
            (JOB, b"null"),
            (PRINTER, b"[]"),
            (PRINTER, b'{"status":"idle","status":"printing"}'),
            (JOB, b'{"state":"wait_cleanup","result":"Failed","result":"Finished"}'),
            (JOB, b'{"state":"printing","progress":NaN}'),
            (PRINTER, b"{}"),
            (PRINTER, b'{"status":[]}'),
            (PRINTER, b'{"status":"other"}'),
            (JOB, b"[]"),
            (JOB, b"{}"),
            (JOB, b'{"state":"finished"}'),
            (JOB, b'{"state":true}'),
            (JOB, b'{"state":"printing","source":"' + b"X" * 1_048_576 + b'"}'),
        ],
        ids=[
            "text",
            "null",
            "array",
            "duplicate-status",
            "ambiguous-result",
            "nan",
            "missing-status",
            "bad-type",
            "unknown-status",
            "job-array",
            "missing-state",
            "unknown-state",
            "boolean",
            "oversize",
        ],
    )
    async def test_rejects_invalid_payload(self, path: str, body: bytes) -> None:
        wire = Wire()
        wire.responses[path] = httpx.Response(200, content=body)
        with pytest.raises(ProviderError) as caught:
            await wire.client().query_snapshot()
        assert caught.value.code == "provider_invalid_response"

    @pytest.mark.parametrize(
        "native,result,expected",
        [
            ("printing", "Finished", "printing"),
            ("pausing", "", "printing"),
            ("paused", "", "paused"),
            ("resuming", "", "paused"),
            ("wait_user_action", "", "busy"),
            ("pre_print", "", "busy"),
            ("post_print", "", "busy"),
            ("wait_cleanup", "", "busy"),
            ("wait_cleanup", None, "busy"),
            ("wait_cleanup", "finished", "busy"),
            ("wait_cleanup", ["Finished"], "busy"),
            ("wait_cleanup", "Finished", "complete"),
            ("wait_cleanup", "Aborted", "cancelled"),
            ("wait_cleanup", "Failed", "error"),
        ],
        ids=[
            "stale-result",
            "pausing",
            "paused",
            "resuming",
            "user",
            "pre",
            "post",
            "unresolved",
            "null",
            "case",
            "list",
            "finished",
            "aborted",
            "failed",
        ],
    )
    async def test_maps_job_state(
        self, native: str, result: object, expected: str
    ) -> None:
        wire = Wire()
        wire.responses[JOB] = httpx.Response(
            200,
            json={
                "state": native,
                "result": result,
                "progress": 0 if expected == "complete" else 1,
                "uuid": RUN,
            },
        )
        snapshot = await wire.client().query_snapshot()
        assert snapshot.state == expected
        assert snapshot.print.run_id == RUN
        assert snapshot.progress == (0 if expected == "complete" else 1)

    @pytest.mark.parametrize(
        "machine,expected",
        [
            ("idle", "standby"),
            ("printing", "busy"),
            ("error", "attention"),
            ("maintenance", "busy"),
            ("booting", "busy"),
            ("waiting_for_peripherals", "busy"),
        ],
        ids=["idle", "race", "fault", "maintenance", "boot", "peripherals"],
    )
    @pytest.mark.parametrize("absent", [True, False], ids=["404", "none"])
    async def test_maps_empty_job(
        self, machine: str, expected: str, absent: bool
    ) -> None:
        wire = Wire()
        wire.responses[PRINTER] = httpx.Response(200, json={"status": machine})
        wire.responses[JOB] = (
            httpx.Response(404, text="missing")
            if absent
            else httpx.Response(
                200,
                json={
                    "state": "none",
                    "name": "stale",
                    "progress": 1,
                    "result": "Finished",
                    "uuid": RUN,
                    "time_elapsed": 120,
                },
            )
        )
        snapshot = await wire.client().query_snapshot()
        assert snapshot.state == expected
        assert snapshot.filename is snapshot.progress is None
        assert snapshot.print.run_id is snapshot.print.total_duration is None

    @pytest.mark.parametrize(
        "name,uuid,elapsed,progress",
        [
            ("../private.gcode", "private", -1, -0.1),
            (r"folder\private", "0" * 36, 1.5, 1.01),
            ("private\n", RUN.replace("-", ""), 2**31, "0.5"),
            ("private" * 600, "{" + RUN + "}", "2", True),
            ("https://private", ["private"], True, []),
            (".", True, [], 10**400),
            (" ", None, None, None),
            (False, 0, {}, {}),
        ],
        ids=["path", "backslash", "control", "length", "url", "dot", "blank", "type"],
    )
    async def test_omits_invalid_fields(
        self, name: object, uuid: object, elapsed: object, progress: object
    ) -> None:
        wire = Wire()
        wire.responses[JOB] = httpx.Response(
            200,
            json={
                "state": "printing",
                "name": name,
                "uuid": uuid,
                "time_elapsed": elapsed,
                "progress": progress,
            },
        )
        snapshot = await wire.client().query_snapshot()
        assert snapshot.state == "printing"
        assert snapshot.filename is snapshot.progress is None
        assert snapshot.print.run_id is snapshot.print.total_duration is None
        assert "private" not in repr(snapshot.raw_payload)

    async def test_maps_sensors(self) -> None:
        wire = Wire()
        wire.responses[PRINTER] = httpx.Response(
            200,
            json={
                "status": "idle",
                "bed": {"temperature": {"current": 33.1, "target": 0}},
                "heads": [
                    {
                        "extruders": [
                            {"hotend": {"temperature": {"current": 21.5, "target": 0}}},
                            None,
                            {
                                "hotend": {
                                    "temperature": {"current": 198.4, "target": 200}
                                }
                            },
                        ]
                    },
                    {
                        "extruders": [
                            {"hotend": {"temperature": {"current": 123, "target": 140}}}
                        ]
                    },
                ],
            },
        )
        wire.responses[JOB] = httpx.Response(404)
        snapshot = await wire.client().query_snapshot()
        assert snapshot.bed == TemperatureSnapshot(33.1, 0)
        assert snapshot.extruder == TemperatureSnapshot(21.5, 0)
        assert snapshot.active_extruder is None
        assert (
            snapshot.temperatures["temperature_sensor nozzle T0"] == snapshot.extruder
        )
        assert snapshot.temperatures[
            "temperature_sensor nozzle T2"
        ] == TemperatureSnapshot(198.4, 200)
        assert snapshot.temperatures[
            "temperature_sensor nozzle T3"
        ] == TemperatureSnapshot(123, 140)

    @pytest.mark.parametrize(
        "current",
        [-273.1, 2000, True, "12", {}, None],
        ids=["sentinel", "high", "bool", "text", "object", "null"],
    )
    async def test_discards_bad_readings(self, current: object) -> None:
        wire = Wire()
        wire.responses[PRINTER] = httpx.Response(
            200,
            json={
                "status": "printing",
                "bed": {"temperature": []},
                "heads": [
                    {
                        "extruders": [
                            {
                                "hotend": {
                                    "temperature": {"current": current, "target": 205}
                                }
                            },
                            {
                                "hotend": {
                                    "temperature": {"current": 195.2, "target": current}
                                }
                            },
                        ]
                    }
                ],
            },
        )
        snapshot = await wire.client().query_snapshot()
        assert snapshot.extruder == TemperatureSnapshot(None, 205)
        assert snapshot.temperatures[
            "temperature_sensor nozzle T1"
        ] == TemperatureSnapshot(195.2, None)
        assert snapshot.bed == TemperatureSnapshot()

    async def test_clears_previous_run(self) -> None:
        wire = Wire()
        wire.responses[JOB] = httpx.Response(404)
        wire.responses[PRINTER] = httpx.Response(200, json={"status": "idle"})
        status = (await wire.client().query_status())["result"]["status"]
        assert status["print_stats"]["filename"] is None
        assert status["print_stats"]["run_id"] is None
        assert status["print_stats"]["total_duration"] is None
        assert status["virtual_sdcard"]["progress"] is None

    async def test_rejects_mismatched_config(self) -> None:
        wire = Wire()
        client = wire.client()
        client.config = DuetConfig(BASE)
        with pytest.raises(ProviderError) as caught:
            await client.info()
        assert caught.value.code == "provider_config_mismatch"
        assert not wire.requests

    async def test_preserves_missing_primary(self) -> None:
        wire = Wire()
        wire.responses[PRINTER] = httpx.Response(
            200,
            json={
                "status": "idle",
                "heads": [
                    {"extruders": None},
                    {
                        "extruders": [
                            {"hotend": {"temperature": {"current": 210, "target": 220}}}
                        ]
                    },
                ],
            },
        )
        wire.responses[JOB] = httpx.Response(404)
        snapshot = await wire.client().query_snapshot()
        assert snapshot.extruder == TemperatureSnapshot()
        assert "temperature_sensor nozzle T0" not in snapshot.temperatures


HISTORY = "/api/v1/history/print_jobs"
START = datetime(2026, 1, 25, 12, 0, tzinfo=UTC)


def history_entry(index: int, **overrides: object) -> dict[str, object]:
    start = START + timedelta(hours=index)
    return {
        "uuid": str(UUID(int=index + 1, version=4)),
        "name": "sample.gcode",
        "datetime_started": start.isoformat(),
        "datetime_finished": (start + timedelta(seconds=1517)).isoformat(),
        "time_elapsed": 1261.0,
        "time_estimated": 1265,
        "time_total": 0,
        "result": "Finished",
        "material_0_amount": 200,
        "material_1_usage": 300,
        "owner": "private",
        **overrides,
    }


@pytest.mark.asyncio
class TestUltiMakerHistory:
    async def test_invalidates_old_pages_after_a_move(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200, json=[history_entry(0), history_entry(1)]
        )
        client = wire.client()
        page = await client.print_history(since=None, limit=1)
        assert not page.complete
        client.config = UltiMakerConfig("https://second.test")
        wire.responses[HISTORY] = httpx.Response(200, json=[])
        page = await client.print_history(since=START, limit=1)
        assert page.complete and not page.runs
        assert [request.url.host for request in wire.requests] == [
            "ultimaker.test",
            "second.test",
        ]

    async def test_bounds_an_unfinished_history_scan(self) -> None:
        offsets = []

        def growing_history(request: httpx.Request) -> httpx.Response:
            offset = int(request.url.params["offset"])
            offsets.append(offset)
            return httpx.Response(
                200, json=[history_entry(offset + i) for i in range(50)]
            )

        client = UltiMakerClient(BASE, transport=httpx.MockTransport(growing_history))
        with pytest.raises(ProviderError) as error:
            await client.print_history(since=None, limit=1)
        assert error.value.code == "provider_history_incomplete"
        assert offsets == list(range(0, 5001, 50))

    async def test_resumes_an_anonymous_replay(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200,
            json=[
                history_entry(3),
                history_entry(1, time_elapsed=1905.0),
                history_entry(2, time_elapsed=1136.0),
                history_entry(0, time_elapsed=1438.0),
            ],
        )
        client = wire.client()
        first = await client.print_history(since=None, limit=2)
        second = await HistoryCursor.after(first.runs[-1]).read(client, limit=2)

        assert not first.complete and second.complete
        assert first.total_runs is None
        assert [run.total_duration_s for run in first.runs + second.runs] == [
            1438,
            1905,
            1136,
            1261,
        ]
        assert all(
            run.print_duration_s is None and run.filament_used_mm is None
            for run in first.runs
        )
        assert "private" not in repr(first)
        assert [
            (request.method, request.url.path, dict(request.url.params))
            for request in wire.requests
        ] == [("GET", HISTORY, {"offset": "0", "count": "50"})]

    @pytest.mark.parametrize(
        ("result", "outcome"),
        [
            ("Finished", RunOutcome.COMPLETED),
            ("Aborted", RunOutcome.CANCELLED),
            ("Failed", RunOutcome.FAILED),
        ],
    )
    async def test_keeps_only_explicit_terminal_evidence(
        self, result: str, outcome: RunOutcome
    ) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200,
            json=[
                history_entry(
                    0,
                    result=result,
                    datetime_started="2026-01-25T13:00:00+01:00",
                    time_elapsed=0,
                ),
                history_entry(1, result=""),
                history_entry(2, result="Cancelled"),
                history_entry(3, result=None),
            ],
        )
        page = await wire.client().print_history(since=None, limit=10)
        assert page.complete
        (run,) = page.runs
        assert run.status == result and run.outcome is outcome
        assert run.started_at == START and run.finished_at == START + timedelta(
            seconds=1517
        )
        assert run.total_duration_s == 0
        assert run.print_duration_s is None

    async def test_converts_legacy_printer_clock(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200,
            json=[
                history_entry(
                    0,
                    datetime_started="2026-01-25T12:00:00",
                    datetime_finished="2026-01-25T12:25:17",
                    time_elapsed=1261.75,
                ),
                history_entry(
                    1,
                    datetime_started="2026-01-25T13:00:00Z",
                    datetime_finished="",
                    time_elapsed=None,
                ),
            ],
        )
        page = await wire.client().print_history(since=None, limit=10)
        first, second = page.runs
        assert first.started_at == START
        assert first.finished_at == START + timedelta(seconds=1517)
        assert first.total_duration_s == 1261.75
        assert second.finished_at is None and second.total_duration_s is None

    @pytest.mark.parametrize(
        "bad",
        [
            {"uuid": "private"},
            {"name": "../file"},
            {"name": None},
            {"datetime_started": {}},
            {"datetime_started": "2026-01-25"},
            {"datetime_started": "2026-01-25T11:00:00-99:00"},
            {"datetime_finished": "2026-01-24T11:00:00Z"},
            {"datetime_finished": "unknown"},
            {"datetime_started": "0001-01-01T00:00:00+01:00"},
        ],
    )
    async def test_rejects_an_unsafe_record(self, bad: dict[str, object]) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(200, json=[history_entry(0, **bad)])
        with pytest.raises(ProviderError) as error:
            await wire.client().print_history(since=None, limit=1)
        assert error.value.code == "provider_invalid_response"
        assert "private" not in str(error.value)

    async def test_filters_by_exact_start(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200, json=[history_entry(0), history_entry(1, time_elapsed=True)]
        )
        page = await wire.client().print_history(since=START, limit=1)
        (run,) = page.runs
        assert run.started_at == START + timedelta(hours=1)
        assert run.total_duration_s is None
        assert page.complete

    @pytest.mark.parametrize(
        "body",
        [
            {},
            [42],
            [history_entry(0), history_entry(0, result="Aborted")],
            [history_entry(0), history_entry(1, uuid=history_entry(0)["uuid"])],
        ],
    )
    async def test_rejects_inconsistent_history(self, body: object) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(200, json=body)
        with pytest.raises(ProviderError) as error:
            await wire.client().print_history(since=None, limit=10)
        assert error.value.code == "provider_invalid_response"

    async def test_rejects_an_oversized_page(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200, json=[history_entry(i) for i in range(51)]
        )
        with pytest.raises(ProviderError) as error:
            await wire.client().print_history(since=None, limit=50)
        assert error.value.code == "provider_invalid_response"
        assert len(wire.requests) == 1

    async def test_detects_an_ignored_offset(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(
            200, json=[history_entry(i) for i in range(50)]
        )
        with pytest.raises(ProviderError) as error:
            await wire.client().print_history(since=None, limit=10)
        assert error.value.code == "provider_invalid_response"
        assert len(wire.requests) == 2

    async def test_handles_an_unavailable_endpoint(self) -> None:
        wire = Wire()
        wire.responses[HISTORY] = httpx.Response(404)
        with pytest.raises(ProviderError) as error:
            await wire.client().print_history(since=None, limit=10)
        assert error.value.code == "provider_endpoint_not_supported"
        assert (await wire.client().query_snapshot()).state == "printing"

    async def test_rejects_an_empty_page_budget(self) -> None:
        wire = Wire()
        with pytest.raises(ValueError, match="limit"):
            await wire.client().print_history(since=None, limit=0)
        assert not wire.requests
