"""The PrusaLink v1 client: authentication, path safety, and status shape.

PrusaLink is the firmware on a stock Prusa MK4/XL, and its API is the least
forgiving one PrintStash speaks. Three things make this file worth having.

**Two authentication modes, chosen by configuration.** Older firmware wants an
`X-Api-Key`; newer wants HTTP Digest with a username and password. Sending the
wrong one produces a 401 that looks exactly like a wrong credential, so the mode
must be honoured from the config without guessing.

**Remote filenames become URL path segments.** A name arriving from the library
is quoted per segment and refused outright if it could climb out of the storage
root. That refusal is the boundary: PrusaLink itself will happily act on
`../../..`, and the file being addressed is on the printer's SD card.

**The status shape shifts between firmware versions.** Telemetry appears under
`temp-bed` or `temp_bed` or flat on the printer object; the job appears at the
top level, nested under `job`, or embedded in the status response; progress is a
number or a `{completion}` mapping. All of them normalize onto one payload, and
the normalizer must not raise on a shape it has not seen — a poller that throws
takes the printer offline in the UI.

Wire-level behaviour against the real PrusaLink emulator lives in the backend's
contract tier; everything here is the client's own logic over a mock transport.
"""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path
from typing import Any

import httpx
import pytest

from printstash_core.printers.contracts import PrinterClient
from printstash_core.printers.models import (
    OctoPrintConfig,
    PrinterSnapshot,
    ProviderError,
    PrusaLinkConfig,
)
from printstash_core.printers.prusalink import (
    PRUSALINK_CAPABILITIES,
    PrusaLinkClient,
    PrusaLinkError,
    PrusaLinkFactory,
)

API_KEY = "key-123"
USERNAME = "maker"
PASSWORD = "not-a-real-password"

PRINTING_STATUS = {
    "printer": {
        "state": "PRINTING",
        "telemetry": {
            "temp-bed": {"actual": 59.5, "target": 60},
            "temp-nozzle": {"actual": 214, "target": 215},
        },
    }
}
PRINTING_JOB = {
    "id": 42,
    "state": "PRINTING",
    "file": {"name": "cube.gcode"},
    "progress": 25,
    "time_printing": 120,
    "time_remaining": 360,
}


def make_client(handler: Any, *, auth_mode: str = "api_key") -> PrusaLinkClient:
    return PrusaLinkClient(
        PrusaLinkConfig(
            "http://prusa.local/",
            auth_mode,
            username=USERNAME,
            password=PASSWORD,
            api_key=API_KEY,
        ),
        transport=httpx.MockTransport(handler),
    )


def responding(**by_path: dict[str, Any]) -> Any:
    """A handler answering the listed paths with JSON, 204 for anything else."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = by_path.get(request.url.path)
        if body is None:
            return httpx.Response(204)
        return httpx.Response(200, json=body)

    return handler


def recording(seen: list[tuple[str, str]], **by_path: Any) -> Any:
    """A handler that records every (method, path) before answering."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        body = by_path.get(request.url.path)
        if body is None:
            return httpx.Response(204)
        return httpx.Response(200, json=body)

    return handler


def failing(fault: type[httpx.RequestError]) -> Any:
    def reply() -> httpx.Response:
        raise fault("private upstream detail")

    return reply


def commanding(reply: Any) -> Any:
    """Answers the reads every command starts with, then replies to the command."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/job":
            return httpx.Response(200, json={"id": 7})
        if request.method == "GET":
            return httpx.Response(204)
        return reply()

    return handler


def recording_raw(seen: list[str], **by_path: Any) -> Any:
    """Records the *encoded* path, which is what actually goes on the wire.

    `httpx.URL.path` is percent-decoded, so it cannot distinguish a literal
    separator from an escaped one — the very thing the quoting is for.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        body = by_path.get(request.url.path)
        if body is None:
            return httpx.Response(204)
        return httpx.Response(200, json=body)

    return handler


class TestClientSetup:
    @pytest.mark.asyncio
    async def test_sends_the_api_key_header_in_api_key_mode(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("X-Api-Key"))
            return httpx.Response(200, json={})

        await make_client(handler).info()

        assert seen == [API_KEY]

    @pytest.mark.asyncio
    async def test_omits_the_api_key_header_in_digest_mode(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("X-Api-Key"))
            return httpx.Response(200, json={})

        await make_client(handler, auth_mode="digest").info()

        # Newer firmware answers a stray API key with a 401 that is
        # indistinguishable from wrong digest credentials.
        assert seen == [None]

    @pytest.mark.asyncio
    async def test_answers_a_digest_challenge_with_the_configured_credentials(
        self,
    ) -> None:
        attempts: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            authorization = request.headers.get("Authorization")
            attempts.append(authorization)
            if authorization is None:
                return httpx.Response(
                    401,
                    headers={"WWW-Authenticate": 'Digest realm="Printer", nonce="abc"'},
                )
            return httpx.Response(200, json={})

        await make_client(handler, auth_mode="digest").info()

        assert attempts[0] is None
        assert f'username="{USERNAME}"' in str(attempts[1])

    @pytest.mark.asyncio
    async def test_logs_in_again_once_the_printer_retires_its_challenge(self) -> None:
        nonces = ["first", "second"]
        seen: list[tuple[str | None, int]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            login = request.headers.get("authorization", "")
            offered = next((nonce for nonce in nonces if nonce in login), None)
            accepted = offered == nonces[0]
            seen.append((offered, 200 if accepted else 401))
            if accepted:
                return httpx.Response(200, json={})
            challenge = f'Digest realm="Printer", nonce="{nonces[0]}"'
            return httpx.Response(401, headers={"WWW-Authenticate": challenge})

        client = make_client(handler, auth_mode="digest")
        await client.info()
        await client.info()
        nonces.reverse()
        await client.info()

        assert seen == [
            (None, 401),
            ("first", 200),
            ("first", 200),
            ("first", 401),
            ("second", 200),
        ]

    def test_strips_a_trailing_slash_from_the_configured_url(self) -> None:
        client = make_client(responding())

        # Every path this client builds starts with `/`, so a retained trailing
        # slash produces `//api/v1/...`, which PrusaLink 404s.
        assert client.base_url == "http://prusa.local"


class TestRequest:
    @pytest.mark.asyncio
    async def test_returns_an_ok_marker_for_a_no_content_response(self) -> None:
        client = make_client(lambda _request: httpx.Response(204))

        assert await client.delete_file("cube.gcode") == {"ok": True}

    @pytest.mark.asyncio
    async def test_returns_an_ok_marker_for_an_empty_body(self) -> None:
        client = make_client(commanding(lambda: httpx.Response(200, content=b"")))

        assert await client.delete_file("cube.gcode") == {"ok": True}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [401, 403])
    async def test_reports_a_rejected_credential_as_an_authentication_failure(
        self, status_code: int
    ) -> None:
        client = make_client(lambda _request: httpx.Response(status_code))

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        # The one cause the operator can act on: the key or password is wrong.
        assert error.value.code == "provider_authentication_failed"

    @pytest.mark.asyncio
    async def test_reports_a_missing_endpoint_distinctly(self) -> None:
        client = make_client(lambda _request: httpx.Response(404))

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        # Older firmware genuinely lacks endpoints; that is a capability
        # problem, not an unreachable printer.
        assert error.value.code == "provider_endpoint_not_supported"

    @pytest.mark.asyncio
    async def test_tolerates_a_missing_endpoint_where_the_caller_allows_it(
        self,
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/job":
                return httpx.Response(404)
            return httpx.Response(200, json=PRINTING_STATUS)

        # An idle printer has no job resource at all, which is not an error.
        status = await make_client(handler).query_status()

        assert status["result"]["status"]["print_stats"]["state"] == "printing"

    @pytest.mark.asyncio
    async def test_reports_a_server_error_as_a_transport_failure(self) -> None:
        client = make_client(lambda _request: httpx.Response(503))

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        assert error.value.code == "provider_transport_error"
        assert error.value.args[0] == "prusalink_http_503"

    @pytest.mark.asyncio
    async def test_reports_a_timeout_distinctly(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("printer did not answer")

        client = make_client(handler)

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        # A timeout is retryable in a way that a 4xx is not.
        assert error.value.code == "provider_timeout"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "address",
        [
            "http://printer.local:71z5",
            "http://printer.local:65536",
            "http://xn--/",
        ],
    )
    async def test_a_malformed_address_is_an_undelivered_provider_error(
        self, address: str
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("no request can be addressed")

        client = PrusaLinkClient(
            PrusaLinkConfig(address, "api_key", api_key=API_KEY),
            transport=httpx.MockTransport(handler),
        )

        with pytest.raises(PrusaLinkError) as failure:
            await client.start("cube.gcode")

        assert failure.value.code == "provider_transport_error"

    @pytest.mark.asyncio
    async def test_wraps_a_connection_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        client = make_client(handler)

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        assert error.value.code == "provider_transport_error"

    @pytest.mark.asyncio
    async def test_reports_a_body_that_is_not_json(self) -> None:
        client = make_client(
            lambda _request: httpx.Response(200, content=b"<html>login</html>")
        )

        with pytest.raises(PrusaLinkError) as error:
            await client.info()

        # A captive portal or a reverse proxy in front of the printer answers
        # 200 with HTML; that must not surface as a JSON decode traceback.
        assert error.value.code == "provider_invalid_response"


class TestFilePath:
    @pytest.mark.asyncio
    async def test_stops_deletion_when_the_selected_storage_changes(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))
        with pytest.raises(PrusaLinkError) as error:
            await client.delete_file("sample.gcode", expected_storage="usb")
        assert error.value.code == "provider_storage_changed"
        assert seen == [("GET", "/api/v1/storage")]

    @pytest.mark.asyncio
    async def test_rechecks_access_before_deletion(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))

        def revoked() -> None:
            raise PermissionError

        with pytest.raises(PermissionError):
            await client.delete_file(
                "sample.gcode", expected_storage="local", before_delete=revoked
            )
        assert seen == [("GET", "/api/v1/storage")]

    @pytest.mark.asyncio
    async def test_keeps_a_nested_path_as_separate_segments(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))

        await client.delete_file("folder/cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("DELETE", "/api/v1/files/local/folder/cube.gcode"),
        ]

    @pytest.mark.asyncio
    async def test_percent_encodes_a_name_with_a_space(self) -> None:
        seen: list[str] = []
        client = make_client(recording_raw(seen))

        await client.delete_file("my part.gcode")

        assert seen == [
            "/api/v1/storage",
            "/api/v1/files/local/my%20part.gcode",
        ]

    @pytest.mark.asyncio
    async def test_normalizes_a_windows_separator(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))

        await client.delete_file("folder\\cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("DELETE", "/api/v1/files/local/folder/cube.gcode"),
        ]

    @pytest.mark.asyncio
    async def test_uses_the_available_storage_for_deletion(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(
            recording(
                seen,
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/usb", "available": True, "read_only": False}
                        ]
                    }
                },
            )
        )

        await client.delete_file("cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("DELETE", "/api/v1/files/usb/cube.gcode"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "remote_filename",
        ["../cube.gcode", "folder/../../cube.gcode", "/cube.gcode", "", "."],
    )
    async def test_refuses_a_name_that_could_leave_the_storage_root(
        self, remote_filename: str
    ) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))

        with pytest.raises(PrusaLinkError) as error:
            await client.delete_file(remote_filename)

        # PrusaLink would act on this path; the refusal has to happen here, and
        # before any request leaves.
        assert error.value.code == "provider_error"
        assert seen == []


class TestInfo:
    @pytest.mark.asyncio
    async def test_returns_the_printers_status_under_a_provider_envelope(self) -> None:
        client = make_client(responding(**{"/api/v1/status": PRINTING_STATUS}))

        assert await client.info() == {
            "result": {"provider": "prusalink", "status": PRINTING_STATUS}
        }


class TestServerInfo:
    @pytest.mark.asyncio
    async def test_answers_with_the_same_payload_as_info(self) -> None:
        client = make_client(responding(**{"/api/v1/status": PRINTING_STATUS}))

        # PrusaLink has no separate server endpoint; the capability is declared
        # supported, so it must answer with something rather than refuse.
        assert await client.server_info() == await client.info()


class TestQueryStatus:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("endpoint", ["status", "job"])
    async def test_rejects_non_object_poll_bodies(self, endpoint: str) -> None:
        replies = {"status": PRINTING_STATUS, "job": PRINTING_JOB}
        client = make_client(
            responding(
                **{
                    f"/api/v1/{key}": [] if key == endpoint else value
                    for key, value in replies.items()
                }
            )
        )
        with pytest.raises(PrusaLinkError) as error:
            await client.query_snapshot()
        assert error.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    async def test_uses_inline_job_when_job_has_no_content(self) -> None:
        inline = {"id": 9, "progress": 34, "time_printing": 0, "time_remaining": 60}
        client = make_client(
            responding(**{"/api/v1/status": {**PRINTING_STATUS, "job": inline}})
        )

        snapshot = await client.query_snapshot()

        assert snapshot.print.run_id == "9"
        assert snapshot.print.print_duration == 0
        assert snapshot.progress == 0.34
        assert snapshot.print.remaining_minutes == 1

    @pytest.mark.asyncio
    async def test_finished_printer_with_retired_job_reports_full_progress(
        self,
    ) -> None:
        client = make_client(
            responding(**{"/api/v1/status": {"printer": {"state": "FINISHED"}}})
        )
        snapshot = await client.query_snapshot()
        assert snapshot.state == "complete"
        assert snapshot.progress == 1.0
        assert snapshot.filename is None

    @pytest.mark.asyncio
    async def test_normalizes_a_printing_status_into_the_shared_envelope(self) -> None:
        client = make_client(
            responding(
                **{"/api/v1/status": PRINTING_STATUS, "/api/v1/job": PRINTING_JOB}
            )
        )

        assert await client.query_status() == {
            "result": {
                "status": {
                    "print_stats": {
                        "state": "printing",
                        "filename": "cube.gcode",
                        "short_filename": None,
                        "message": "",
                        "print_duration": 120,
                        "remaining_minutes": 6,
                        "run_id": "42",
                        "external_display_name": None,
                        "external_nozzle_diameter": None,
                    },
                    "gcode_move": {"speed_factor": None, "extrude_factor": None},
                    "virtual_sdcard": {"progress": 0.25, "file_size": None},
                    "heater_bed": {"temperature": 59.5, "target": 60},
                    "extruder": {"temperature": 214, "target": 215},
                    "prusalink": {
                        "job_id": 42,
                        "time_remaining": 360,
                        "attention": False,
                    },
                }
            }
        }

    @pytest.mark.asyncio
    async def test_full_poll_clears_missing_readings(self) -> None:
        seen: list[tuple[str, str]] = []
        printer = {"state": "PRINTING", "speed": 125, "flow": 95}
        job = {
            **PRINTING_JOB,
            "file": {
                "display_name": "Demo",
                "size": 10,
                "meta": {"nozzle_diameter": 0.6},
            },
        }
        client = make_client(
            recording(
                seen, **{"/api/v1/status": {"printer": printer}, "/api/v1/job": job}
            )
        )

        first = await client.query_snapshot()
        assert first.print.external_nozzle_diameter == 0.6
        assert first.gcode_move.extrude_factor == 0.95
        del printer["speed"]
        del printer["flow"]
        del job["file"]
        del job["time_remaining"]
        second = await client.query_snapshot()

        assert first.gcode_move.speed_factor == 1.25
        assert first.print.remaining_minutes == 6
        current = second.to_legacy_payload()["result"]["status"]
        assert current["print_stats"]["remaining_minutes"] is None
        assert current["gcode_move"]["speed_factor"] is None
        assert current["gcode_move"]["extrude_factor"] is None
        assert current["print_stats"]["external_nozzle_diameter"] is None
        assert current["print_stats"]["external_display_name"] is None
        assert current["virtual_sdcard"]["file_size"] is None
        assert (
            sorted(seen)
            == [("GET", "/api/v1/job")] * 2 + [("GET", "/api/v1/status")] * 2
        )


class TestSlicerEstimate:
    @pytest.mark.parametrize(
        ("meta", "expected"),
        [
            pytest.param({"filament used [g]": 0}, 0, id="zero"),
            pytest.param({"filament used [g]": "12.5"}, 12.5, id="numeric-text"),
            pytest.param({"filament used [g] per tool": [5, 0, 7.5]}, 12.5, id="tools"),
            pytest.param(
                {"filament used [g]": 10, "filament used [g] per tool": [15, 5]},
                10,
                id="prefer-total",
            ),
        ],
    )
    def test_reads_slicer_grams(self, meta, expected):
        job = {**PRINTING_JOB, "file": {"name": "cube.gcode", "meta": meta}}

        status = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)

        assert status["print_stats"]["slicer_filament_g"] == expected
        assert "filament_used" not in status["print_stats"]

    @pytest.mark.parametrize(
        "meta",
        [
            pytest.param(None, id="missing"),
            pytest.param([], id="not-an-object"),
            pytest.param({"filament used [mm]": 100}, id="length"),
            pytest.param({"filament used [g]": True}, id="boolean"),
            pytest.param({"filament used [g]": -1}, id="negative"),
            pytest.param({"filament used [g]": "NaN"}, id="not-finite"),
            pytest.param({"filament used [g]": 10**12}, id="oversized"),
            pytest.param({"filament used [g] per tool": []}, id="empty"),
            pytest.param({"filament used [g] per tool": [5, None]}, id="incomplete"),
            pytest.param({"filament used [g] per tool": [5, -1]}, id="bad-tool"),
        ],
    )
    def test_ignores_invalid_slicer_grams(self, meta):
        job = {**PRINTING_JOB, "file": {"name": "cube.gcode", "meta": meta}}

        status = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)

        assert "slicer_filament_g" not in status["print_stats"]


class TestNormalizeStatus:
    def test_cannot_mix_prusalink_runs(self) -> None:
        status = {
            **PRINTING_STATUS,
            "job": {"id": 43, "time_remaining": 90, "progress": 5},
        }
        old = {
            **PRINTING_JOB,
            "state": "FINISHED",
            "file": {
                "name": "old.gcode",
                "meta": {"filament used [g]": 34, "nozzle_diameter": 0.6},
            },
        }

        normalized = PrusaLinkClient._normalize_status(status, {"job": old})
        snapshot = PrinterSnapshot.from_legacy_payload(normalized)

        assert snapshot.print.run_id == "43"
        assert snapshot.state == "printing"
        assert snapshot.progress == 0.05
        assert snapshot.print.remaining_minutes == 2
        assert snapshot.filename is None
        assert snapshot.print.slicer_filament_g is None
        assert snapshot.print.external_nozzle_diameter is None

    def test_reads_prusalink_file_metadata_once(self) -> None:
        job = {
            **PRINTING_JOB,
            "file": {
                "name": "TEST_1~1.BGC",
                "display_name": "Test 1.bgcode",
                "size": 72042,
                "meta": {
                    "nozzle_diameter": 0.4,
                    "filament used [g]": 4.81,
                    "filament used [g] per tool": [4.81],
                },
            },
        }
        normalized = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)
        snapshot = PrinterSnapshot.from_legacy_payload(normalized)

        assert snapshot.filename == "Test 1.bgcode"
        assert snapshot.print.external_display_name == "Test 1.bgcode"
        assert snapshot.print.file_size == 72042
        assert snapshot.print.external_nozzle_diameter == 0.4
        assert snapshot.print.slicer_filament_g == 4.81
        assert snapshot.print.filament_used is None

    @pytest.mark.parametrize(
        ("file", "filename"),
        [
            pytest.param(
                {"name": "GEAR~1.BGC", "display_name": "gear.bgcode", "path": "/usb"},
                "gear.bgcode",
                id="buddy",
            ),
            pytest.param(
                {
                    "name": "GEAR~1.BGC",
                    "display_name": "gear.bgcode",
                    "path": "/usb/SPAREP~1/A",
                },
                "SPAREP~1/A/gear.bgcode",
                id="buddy-folder",
            ),
            pytest.param(
                {
                    "name": "gear.gcode",
                    "display_name": "gear.gcode",
                    "path": "/PrusaLink gcodes/gear.gcode",
                },
                "gear.gcode",
                id="raspberry-pi",
            ),
            pytest.param(
                {"name": "gear.gcode", "path": "/PrusaLink gcodes/sub/gear.gcode"},
                "sub/gear.gcode",
                id="raspberry-pi-folder",
            ),
            pytest.param(
                {"name": "GEAR~1.BGC", "display_name": "", "path": "/usb"},
                "GEAR~1.BGC",
                id="no-long-name",
            ),
            pytest.param(
                {"name": "GEAR~1.BGC", "display_name": "a/b.gcode"},
                "GEAR~1.BGC",
                id="separator-in-long-name",
            ),
            pytest.param(
                {"name": "gear.gcode", "path": "usb/sub"},
                "gear.gcode",
                id="relative-path",
            ),
        ],
    )
    def test_names_the_file_a_listing_names(
        self, file: dict[str, str], filename: str
    ) -> None:
        normalized = PrusaLinkClient._normalize_status(
            PRINTING_STATUS, {**PRINTING_JOB, "file": file}
        )

        assert normalized["print_stats"]["filename"] == filename

    @pytest.mark.parametrize(
        ("flow", "expected"),
        [
            (95, 0.95),
            (125, 1.25),
            (0, None),
            (None, None),
            (False, None),
            (-1, None),
            (12.5, None),
            (float("inf"), None),
            (1000, None),
        ],
    )
    def test_converts_only_reported_flow(
        self, flow: object, expected: float | None
    ) -> None:
        status = {"printer": {"flow": flow, "fan_print": 1500}}
        normalized = PrusaLinkClient._normalize_status(status, {})
        assert normalized["gcode_move"]["extrude_factor"] == expected
        assert "fan" not in normalized

    def test_keeps_attention_on_a_paused_job(self) -> None:
        status = {"printer": {"state": "ATTENTION"}, "job": {"id": 42}}
        normalized = PrusaLinkClient._normalize_status(
            status, {**PRINTING_JOB, "state": "PAUSED"}
        )
        assert normalized["print_stats"]["state"] == "paused"
        assert normalized["prusalink"]["attention"] is True

    @pytest.mark.parametrize("value", [True, -1, "NaN", [0.4], float("inf")])
    def test_discards_invalid_job_fields(self, value: object) -> None:
        job = {
            **PRINTING_JOB,
            "time_printing": value,
            "file": {
                "display_name": 34,
                "size": value,
                "meta": {"nozzle_diameter": value},
            },
        }
        normalized = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)
        assert normalized["print_stats"]["print_duration"] is None
        assert normalized["print_stats"]["external_display_name"] is None
        assert normalized["print_stats"]["external_nozzle_diameter"] is None
        assert normalized["virtual_sdcard"]["file_size"] is None

    @pytest.mark.parametrize(
        ("state", "seconds", "minutes"),
        [
            pytest.param("PRINTING", 61, 2, id="partial-minute"),
            pytest.param("PRINTING", 0, 0, id="zero"),
            pytest.param("PAUSED", 120, 2, id="paused"),
            pytest.param("ATTENTION", 1, 1, id="waiting-for-user"),
            pytest.param("BUSY", 60, 1, id="busy"),
        ],
    )
    def test_reports_minutes_for_an_active_print(
        self, state: str, seconds: int, minutes: int
    ) -> None:
        job = {**PRINTING_JOB, "state": state, "time_remaining": seconds}
        inline = {"id": 42, "time_remaining": 300}

        status = PrusaLinkClient._normalize_status({"job": inline}, {"job": job})

        assert status["print_stats"]["remaining_minutes"] == minutes
        assert status["prusalink"] == {
            "job_id": 42,
            "time_remaining": seconds,
            "attention": state == "ATTENTION",
        }

    @pytest.mark.parametrize(
        ("inline", "job", "seconds", "minutes"),
        [
            pytest.param({"id": 0}, {"id": "0"}, 61, 2, id="same-counter"),
            pytest.param({"id": 42}, {"job": {"id": 42}}, 61, 2, id="nested"),
            pytest.param({}, {}, 61, 2, id="inline-only"),
            pytest.param({"id": 42}, PRINTING_JOB, 360, 6, id="prefer-job"),
            pytest.param({"id": 42}, {"id": 43}, 61, 2, id="different-run"),
            pytest.param({}, {"id": 42}, None, None, id="missing-inline-id"),
            pytest.param(
                {"id": 42}, {"state": "PRINTING"}, None, None, id="missing-job-id"
            ),
            pytest.param({"id": True}, {"id": 1}, None, None, id="invalid-inline-id"),
            pytest.param({}, {"state": "PRINTING"}, None, None, id="both-unidentified"),
        ],
    )
    def test_reads_inline_seconds_for_the_same_run(
        self,
        inline: dict[str, object],
        job: dict[str, object],
        seconds: int | None,
        minutes: int | None,
    ) -> None:
        reply = {**PRINTING_STATUS, "job": {**inline, "time_remaining": 61}}

        status = PrusaLinkClient._normalize_status(reply, job)

        assert status["prusalink"]["time_remaining"] == seconds
        assert status["print_stats"]["remaining_minutes"] == minutes

    @pytest.mark.parametrize(
        ("speed", "factor"),
        [
            pytest.param(0, 0, id="zero"),
            pytest.param(100, 1, id="normal"),
            pytest.param(125, 1.25, id="override"),
            pytest.param("50", 0.5, id="numeric-text"),
            pytest.param(999, 9.99, id="maximum"),
        ],
    )
    def test_reports_speed_as_a_factor(self, speed: object, factor: float) -> None:
        printer = {"speed": speed, "fan_print": 80, "fan_hotend": 4200, "flow": 95}

        status = PrusaLinkClient._normalize_status({"printer": printer}, {})
        snapshot = PrinterSnapshot.from_legacy_payload(status)

        assert snapshot.gcode_move.speed_factor == factor
        assert snapshot.fan_speed is None

    @pytest.mark.parametrize(
        "state", ["IDLE", "FINISHED", "STOPPED", "ERROR", "CALIBRATING"]
    )
    def test_clears_the_countdown_outside_an_active_print(self, state: str) -> None:
        job = {**PRINTING_JOB, "state": state}

        status = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)

        assert status["print_stats"]["remaining_minutes"] is None
        assert status["prusalink"]["time_remaining"] == 360

    @pytest.mark.parametrize("seconds", [None, False, -1, "bad", float("inf"), 2**31])
    def test_clears_invalid_job_seconds(self, seconds: object) -> None:
        inline = {"id": 42, "time_remaining": 300}
        job = {**PRINTING_JOB, "time_remaining": seconds}

        status = PrusaLinkClient._normalize_status({"job": inline}, job)

        assert status["print_stats"]["remaining_minutes"] is None

    @pytest.mark.parametrize(
        "speed",
        [None, True, -1, 1.5, "bad", float("nan"), 1000, 10**400],
        ids=[
            "null",
            "boolean",
            "negative",
            "fractional",
            "malformed",
            "nan",
            "too-fast",
            "overflow",
        ],
    )
    def test_clears_invalid_speed(self, speed: object) -> None:
        status = PrusaLinkClient._normalize_status(
            {"printer": {"speed": speed}}, PRINTING_JOB
        )

        assert status["gcode_move"]["speed_factor"] is None

    @pytest.mark.parametrize(
        ("raw", "normalized"),
        [
            ("IDLE", "standby"),
            ("OPERATIONAL", "standby"),
            ("READY", "standby"),
            ("BUSY", "printing"),
            ("PRINTING", "printing"),
            ("PAUSED", "paused"),
            ("FINISHED", "complete"),
            ("COMPLETE", "complete"),
            ("STOPPED", "cancelled"),
            ("CANCELLED", "cancelled"),
            ("ERROR", "attention"),
            ("ATTENTION", "attention"),
        ],
    )
    def test_translates_every_prusalink_state(self, raw: str, normalized: str) -> None:
        status = PrusaLinkClient._normalize_status({"printer": {"state": raw}}, {})

        assert status["print_stats"]["state"] == normalized

    @pytest.mark.parametrize(
        ("raw", "normalized"),
        [
            ("PRINTING", "printing"),
            ("PAUSED", "paused"),
            ("ATTENTION", "paused"),
            ("ERROR", "attention"),
        ],
    )
    def test_translates_the_state_of_a_job(self, raw: str, normalized: str) -> None:
        """A job in attention waits for a person, and Prusa's firmware calls it paused."""
        status = PrusaLinkClient._normalize_status(
            {"printer": {"state": raw}}, {**PRINTING_JOB, "state": raw}
        )

        assert status["print_stats"]["state"] == normalized
        assert status["print_stats"]["filename"] == "cube.gcode"

    @pytest.mark.parametrize(
        ("job_id", "run_id"),
        [
            (42, "42"),
            (0, "0"),
            ("17", "17"),
            (None, None),
            (True, None),
            (-1, None),
            ("x", None),
        ],
    )
    def test_reports_the_job_counter_as_the_run_id(
        self, job_id: object, run_id: str | None
    ) -> None:
        # Both PrusaLink implementations keep this counter in EEPROM: it
        # survives reboots and changes with every run, so it tells a reprint
        # of one file from a repeated report of the last run.
        status = PrusaLinkClient._normalize_status(
            {"printer": {"state": "PRINTING"}},
            {"id": job_id, "state": "PRINTING", "file": {"name": "cube.gcode"}},
        )

        assert status["print_stats"]["run_id"] == run_id

    def test_passes_an_unknown_state_through_lower_cased(self) -> None:
        status = PrusaLinkClient._normalize_status(
            {"printer": {"state": "CALIBRATING"}}, {}
        )

        assert status["print_stats"]["state"] == "calibrating"

    def test_defaults_to_standby_when_no_state_is_reported(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {})

        assert status["print_stats"]["state"] == "standby"

    def test_prefers_the_job_state_over_the_printer_state(self) -> None:
        status = PrusaLinkClient._normalize_status(
            {"printer": {"state": "BUSY"}}, {"state": "PAUSED"}
        )

        # The printer reports BUSY throughout a paused print; only the job
        # knows it is paused, which is what the operator needs to see.
        assert status["print_stats"]["state"] == "paused"

    def test_reads_a_job_nested_under_a_job_key(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {"job": {"id": 7}})

        assert status["prusalink"]["job_id"] == 7

    def test_reads_a_job_embedded_in_the_status_response(self) -> None:
        status = PrusaLinkClient._normalize_status({"job": {"id": 9}}, {})

        # Some firmware returns the job inline and 404s `/api/v1/job`.
        assert status["prusalink"]["job_id"] == 9

    def test_reads_progress_from_a_completion_mapping(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {"progress": {"completion": 40}})

        assert status["virtual_sdcard"] == {"file_size": None, "progress": 0.4}

    def test_reads_progress_from_a_percentage_field(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {"progress_percent": 60})

        assert status["virtual_sdcard"] == {"file_size": None, "progress": 0.6}

    @pytest.mark.parametrize(
        "value", [None, "n/a", "NaN", "-inf", float("inf"), True, 10**400]
    )
    def test_omits_unusable_progress(self, value: object) -> None:
        status = PrusaLinkClient._normalize_status({}, {"progress": value})

        assert status["virtual_sdcard"] == {"file_size": None, "progress": None}

    def test_preserves_zero_before_alternate_progress(self) -> None:
        status = PrusaLinkClient._normalize_status(
            {}, {"progress": 0, "progress_percent": 60}
        )

        assert status["virtual_sdcard"] == {"file_size": None, "progress": 0.0}

    @pytest.mark.parametrize(
        ("reported", "progress"), [(-10, 0.0), (140, 1.0), (0, 0.0), ("25", 0.25)]
    )
    def test_clamps_progress_into_the_unit_range(
        self, reported: object, progress: float
    ) -> None:
        status = PrusaLinkClient._normalize_status({}, {"progress": reported})

        assert status["virtual_sdcard"] == {"file_size": None, "progress": progress}

    def test_reads_underscored_telemetry_keys(self) -> None:
        status = PrusaLinkClient._normalize_status(
            {
                "printer": {
                    "telemetry": {
                        "temp_bed": {"actual": 50, "target": 55},
                        "temp_nozzle": {"actual": 200, "target": 210},
                    }
                }
            },
            {},
        )

        # Firmware versions disagree on the separator, and a missed reading
        # renders as a printer with no temperatures at all.
        assert status["heater_bed"] == {"temperature": 50, "target": 55}
        assert status["extruder"] == {"temperature": 200, "target": 210}

    def test_reads_temperatures_reported_flat_on_the_printer(self) -> None:
        status = PrusaLinkClient._normalize_status(
            {
                "printer": {
                    "temp_bed": 51,
                    "target_bed": 56,
                    "temp_nozzle": 201,
                    "target_nozzle": 211,
                }
            },
            {},
        )

        assert status["heater_bed"] == {"temperature": 51, "target": 56}
        assert status["extruder"] == {"temperature": 201, "target": 211}

    def test_reports_no_temperatures_rather_than_raising_when_none_are_sent(
        self,
    ) -> None:
        status = PrusaLinkClient._normalize_status({"printer": {}}, {})

        assert status["heater_bed"] == {"temperature": None, "target": None}

    @pytest.mark.parametrize(
        "status_payload",
        [
            {"printer": "unavailable"},
            {"printer": {"telemetry": "unavailable"}},
            {"printer": {"telemetry": {"temp-bed": "unavailable"}}},
        ],
    )
    def test_survives_a_status_payload_of_the_wrong_shape(
        self, status_payload: dict[str, Any]
    ) -> None:
        # A normalizer that raises here takes the printer offline in the UI for
        # as long as the firmware keeps sending that shape.
        status = PrusaLinkClient._normalize_status(status_payload, {})

        assert status["print_stats"]["state"] == "standby"

    def test_falls_back_to_the_jobs_filename_field(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {"filename": "cube.gcode"})

        assert status["print_stats"]["filename"] == "cube.gcode"

    def test_preserves_zero_print_time(self) -> None:
        job = {**PRINTING_JOB, "time_printing": 0, "time_elapsed": 120}

        status = PrusaLinkClient._normalize_status(PRINTING_STATUS, job)

        assert status["print_stats"]["print_duration"] == 0

    def test_falls_back_to_the_elapsed_time_field(self) -> None:
        status = PrusaLinkClient._normalize_status({}, {"time_elapsed": 90})

        assert status["print_stats"]["print_duration"] == 90

    def test_surfaces_an_error_message_from_the_status(self) -> None:
        status = PrusaLinkClient._normalize_status({"message": "Heating failed"}, {})

        assert status["print_stats"]["message"] == "Heating failed"


class TestQuerySnapshot:
    @pytest.mark.asyncio
    async def test_returns_the_same_reading_as_the_legacy_envelope(self) -> None:
        client = make_client(
            responding(
                **{"/api/v1/status": PRINTING_STATUS, "/api/v1/job": PRINTING_JOB}
            )
        )

        legacy = await client.query_status()
        snapshot = await client.query_snapshot()

        assert snapshot == PrinterSnapshot.from_legacy_payload(legacy)


class TestListFiles:
    @pytest.mark.asyncio
    async def test_uses_the_available_storage_reported_by_the_printer(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(
            recording(
                seen,
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {
                                "path": "/sdcard/",
                                "available": True,
                                "read_only": True,
                            },
                            {
                                "path": "/usb/",
                                "available": True,
                                "read_only": False,
                            },
                        ]
                    },
                    "/api/v1/files/usb/": {
                        "children": [{"name": "core-one.gcode", "type": "PRINT_FILE"}]
                    },
                },
            )
        )

        files = await client.list_files()

        assert [item["path"] for item in files] == ["core-one.gcode"]
        assert seen == [
            ("GET", "/api/v1/storage"),
            ("GET", "/api/v1/files/usb/"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [404, 204])
    async def test_falls_back_to_local_when_storage_discovery_is_unavailable(
        self,
        status: int,
    ) -> None:
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path == "/api/v1/storage":
                return httpx.Response(status)
            return httpx.Response(200, json={"children": []})

        assert await make_client(handler).list_files() == []
        assert seen == [
            ("GET", "/api/v1/storage"),
            ("GET", "/api/v1/files/local/"),
        ]

    @pytest.mark.asyncio
    async def test_reports_when_the_printer_has_no_available_storage(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/usb/", "available": False, "read_only": False}
                        ]
                    }
                }
            )
        )

        with pytest.raises(PrusaLinkError) as error:
            await client.list_files()

        assert error.value.code == "provider_storage_unavailable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["list", "delete", "start", "upload"])
    @pytest.mark.parametrize(
        ("status", "document"),
        [
            (206, {"storage_list": [{"available": True, "path": "/usb"}]}),
            (302, {"storage_list": [{"available": True, "path": "/usb"}]}),
            (200, {"error": "private-detail"}),
            (200, {"ok": False}),
            (200, {"success": False}),
            (200, {}),
            (200, []),
            (200, None),
            (200, {"children": []}),
            (
                200,
                {
                    "error": "busy",
                    "storage_list": [{"available": True, "path": "/usb"}],
                },
            ),
        ],
    )
    async def test_rejects_unconfirmed_storage_before_file_access(
        self, operation: str, status: int, document: object, tmp_path: Path
    ) -> None:
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path == "/api/v1/storage":
                return httpx.Response(status, json=document)
            return httpx.Response(200, json={"children": []})

        client = make_client(handler)
        with pytest.raises(PrusaLinkError) as error:
            if operation == "list":
                await client.list_files()
            elif operation == "delete":
                await client.delete_file("cube.gcode")
            elif operation == "upload":
                await client.upload(tmp_path / "not-read.gcode", "cube.gcode")
            else:
                await client.start("cube.gcode")

        assert error.value.code == "provider_invalid_response"
        assert seen == [("GET", "/api/v1/storage")]

    @pytest.mark.asyncio
    async def test_reports_a_malformed_storage_listing(self) -> None:
        client = make_client(
            responding(**{"/api/v1/storage": {"storage_list": "unavailable"}})
        )

        with pytest.raises(PrusaLinkError) as error:
            await client.list_files()

        assert error.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "path",
        [None, "usb", "/nested/usb", "/", "/.."],
        ids=["missing", "relative", "nested", "root", "parent"],
    )
    async def test_rejects_an_invalid_advertised_storage_path(
        self, path: object
    ) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": path, "available": True, "read_only": False}
                        ]
                    }
                }
            )
        )

        with pytest.raises(PrusaLinkError) as error:
            await client.list_files()

        assert error.value.code == "provider_storage_unavailable"

    @pytest.mark.asyncio
    async def test_lists_the_only_available_read_only_storage(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(
            recording(
                seen,
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/sdcard", "available": True, "read_only": True}
                        ]
                    },
                    "/api/v1/files/sdcard/": {"children": []},
                },
            )
        )

        assert await client.list_files() == []
        assert seen[-1] == ("GET", "/api/v1/files/sdcard/")

    @pytest.mark.asyncio
    async def test_flattens_a_folder_into_full_paths(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/files/local/": {
                        "children": [
                            {
                                "name": "sub",
                                "type": "FOLDER",
                                "children": [
                                    {"name": "cube.gcode", "type": "PRINT_FILE"}
                                ],
                            }
                        ]
                    }
                }
            )
        )

        # The path is what `start` and `delete_file` are called with later, so a
        # bare filename here would address the wrong file.
        assert [item["path"] for item in await client.list_files()] == [
            "sub/cube.gcode"
        ]

    @pytest.mark.asyncio
    async def test_asks_for_a_folder_listed_without_its_content(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/files/local/": {
                        "children": [
                            {
                                "name": "SPAREP~1",
                                "display_name": "spare parts",
                                "type": "FOLDER",
                            },
                            {"name": "cube.gcode", "type": "PRINT_FILE"},
                        ]
                    },
                    "/api/v1/files/local/SPAREP~1": {
                        "type": "FOLDER",
                        "children": [{"name": "deep", "type": "FOLDER"}],
                    },
                    "/api/v1/files/local/SPAREP~1/deep": {
                        "type": "FOLDER",
                        "children": [{"name": "gear.gcode", "type": "PRINT_FILE"}],
                    },
                }
            )
        )

        assert [item["path"] for item in await client.list_files()] == [
            "cube.gcode",
            "SPAREP~1/deep/gear.gcode",
        ]

    @pytest.mark.asyncio
    async def test_fails_when_a_folder_cannot_be_read(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/files/local/":
                folder = {"name": "sub", "type": "FOLDER"}
                return httpx.Response(200, json={"children": [folder]})
            return httpx.Response(404 if "storage" in request.url.path else 500)

        with pytest.raises(PrusaLinkError):
            await make_client(handler).list_files()

    @pytest.mark.asyncio
    async def test_stops_at_folders_that_never_end(self) -> None:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/storage":
                return httpx.Response(404)
            asked.append(request.url.path)
            folder = {"name": "sub", "path": "sub", "type": "FOLDER"}
            return httpx.Response(200, json={"children": [folder]})

        with pytest.raises(PrusaLinkError) as error:
            await make_client(handler).list_files()

        assert error.value.code == "provider_invalid_response"
        assert len(asked) <= 500

    @pytest.mark.asyncio
    async def test_reports_file_size_alongside_modification_time(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/files/local/": {
                        "children": [
                            {
                                "name": "cube.gcode",
                                "type": "PRINT_FILE",
                                "size": 2048,
                                "m_timestamp": 1700000000,
                            }
                        ]
                    }
                }
            )
        )

        assert await client.list_files() == [
            {
                "storage_root": "local",
                "path": "cube.gcode",
                "filename": "cube.gcode",
                "size": 2048,
                "modified": 1700000000,
            }
        ]

    @pytest.mark.asyncio
    async def test_prefers_a_display_name_over_the_short_name(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/files/local/": {
                        "children": [
                            {
                                "name": "CUBE~1.GCO",
                                "display_name": "cube.gcode",
                                "type": "PRINT_FILE",
                            }
                        ]
                    }
                }
            )
        )

        (file,) = await client.list_files()
        assert (file["path"], file["filename"]) == ("cube.gcode", "cube.gcode")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("display_name", [None, ""])
    async def test_uses_the_short_name_without_a_display_label(
        self, display_name: str | None
    ) -> None:
        body = {"files": [{"name": "CUBE~1.GCO", "display_name": display_name}]}
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        assert (await client.list_files())[0]["filename"] == "CUBE~1.GCO"

    @pytest.mark.asyncio
    async def test_ignores_firmware_beside_print_files(self) -> None:
        body = {
            "children": [
                {"name": "update.bbf", "type": "FIRMWARE"},
                {
                    "name": "GEAR~1.BGC",
                    "display_name": "gear.bgcode",
                    "type": "PRINT_FILE",
                },
            ]
        }
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        assert [row["path"] for row in await client.list_files()] == ["gear.bgcode"]

    @pytest.mark.asyncio
    async def test_keeps_a_zero_modification_timestamp(self) -> None:
        body = {"files": [{"path": "part.gcode", "m_timestamp": 0, "modified": 123}]}
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        assert (await client.list_files())[0]["modified"] == 0

    @pytest.mark.asyncio
    async def test_reads_a_listing_under_a_files_key(self) -> None:
        client = make_client(
            responding(
                **{
                    "/api/v1/files/local/": {
                        "files": [{"name": "cube.gcode", "type": "PRINT_FILE"}]
                    }
                }
            )
        )

        assert [item["path"] for item in await client.list_files()] == ["cube.gcode"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [[], {"files": []}, {"children": []}])
    async def test_returns_nothing_for_an_empty_listing(self, body: object) -> None:
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        assert await client.list_files() == []

    @pytest.mark.asyncio
    async def test_preserves_provider_paths_in_nested_listings(self) -> None:
        body = {
            "type": "FOLDER",
            "children": [
                {"type": "folder", "name": "empty", "children": []},
                {
                    "type": "FOLDER",
                    "name": "models",
                    "children": [
                        {
                            "type": "FOLDER",
                            "name": "parts",
                            "children": [
                                {"display_name": "gear.bgcode"},
                                {
                                    "path": "other/CUBE~1.GCO",
                                    "display_name": "cube.gcode",
                                },
                            ],
                        }
                    ],
                },
            ],
        }
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        assert [row["path"] for row in await client.list_files()] == [
            "models/parts/gear.bgcode",
            "other/CUBE~1.GCO",
        ]

    @pytest.mark.asyncio
    async def test_reads_a_listing_returned_as_a_bare_array(self) -> None:
        client = make_client(
            responding(**{"/api/v1/files/local/": [{"name": "a.gcode"}]})
        )

        # A plugin or a proxy in front of the printer can answer with an array.
        # `body.get` is evaluated before any inline fallback, so the list case
        # has to be tested first or this raises AttributeError out of the poll
        # loop.
        assert [item["path"] for item in await client.list_files()] == ["a.gcode"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            None,
            "unavailable",
            {},
            {"children": "unavailable"},
            {"files": None},
            {"error": {}, "children": []},
            {"success": False, "children": []},
            {"ok": False, "files": [{"name": "cube.gcode"}]},
            {"children": [], "files": [{"name": "cube.gcode"}]},
            {"type": "PRINT_FILE", "children": []},
        ],
    )
    async def test_rejects_an_unconfirmed_listing(self, body: object) -> None:
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        with pytest.raises(PrusaLinkError) as error:
            await client.list_files()

        assert error.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [204, 206, 302])
    async def test_requires_a_complete_file_response(self, status: int) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/storage":
                return httpx.Response(404)
            return httpx.Response(status, json={"children": []})

        with pytest.raises(PrusaLinkError) as error:
            await make_client(handler).list_files()

        assert error.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "item",
        [
            "cube.gcode",
            None,
            {},
            {"name": "  "},
            {"name": 1},
            {"name": False, "display_name": "cube.gcode"},
            {"path": [], "name": "cube.gcode"},
            {"path": None, "name": "cube.gcode"},
            {"type": None, "name": "cube.gcode"},
            {"type": " ", "name": "cube.gcode"},
            {"name": "sub", "type": "FOLDER", "files": [{"name": "lost.gcode"}]},
            {"name": "sub", "type": "FOLDER", "children": [], "ok": False},
            {"path": " / "},
            {"name": "bad\0.gcode"},
            {"display_name": {}},
            {"name": "sub", "type": ["FOLDER"]},
            {"name": "cube.gcode", "children": [{"name": "lost.gcode"}]},
            {"name": "sub", "type": "FOLDER"},
            {"name": "sub", "type": "FOLDER", "children": "broken"},
            {"name": "sub", "type": "FOLDER", "children": None},
            {"type": "FOLDER", "children": [{"name": "lost.gcode"}]},
            {"name": "sub", "type": "FOLDER", "children": [{"name": "a.gcode"}, {}]},
            {"name": "sub", "type": "FOLDER", "children": [], "error": "failed"},
        ],
    )
    async def test_rejects_the_whole_listing_for_a_bad_entry(
        self, item: object
    ) -> None:
        body = {"children": [{"name": "valid.gcode"}, item]}
        client = make_client(responding(**{"/api/v1/files/local/": body}))

        with pytest.raises(PrusaLinkError) as error:
            await client.list_files()

        assert error.value.code == "provider_invalid_response"


class TestUpload:
    @pytest.mark.asyncio
    async def test_puts_the_file_bytes_at_the_remote_path(self, tmp_path: Path) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        sent: list[tuple[str, str, bytes]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                sent.append((request.method, request.url.path, request.content))
            return httpx.Response(204)

        await make_client(handler).upload(source, "folder/cube.gcode")

        assert sent == [("PUT", "/api/v1/files/local/folder/cube.gcode", b"G28\n")]

    @pytest.mark.asyncio
    async def test_uses_a_reported_writable_storage(self, tmp_path: Path) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        seen: list[tuple[str, str]] = []
        client = make_client(
            recording(
                seen,
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/sdcard", "available": True, "read_only": True},
                            {"path": "/usb", "available": True, "read_only": False},
                        ]
                    }
                },
            )
        )

        await client.upload(source, "cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("PUT", "/api/v1/files/usb/cube.gcode"),
        ]

    @pytest.mark.asyncio
    async def test_refuses_upload_when_only_read_only_storage_is_available(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        client = make_client(
            responding(
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/sdcard", "available": True, "read_only": True}
                        ]
                    }
                }
            )
        )

        with pytest.raises(PrusaLinkError) as error:
            await client.upload(source, source.name)

        assert error.value.code == "provider_storage_unavailable"

    @pytest.mark.asyncio
    async def test_uploads_gcode_without_asking_the_printer_to_start(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        headers: list[httpx.Headers] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                headers.append(request.headers)
            return httpx.Response(204)

        await make_client(handler).upload(source, "cube.gcode")

        # Without `Print-After-Upload: ?0` PrusaLink starts printing the file
        # the moment it lands, bypassing the queue entirely.
        assert headers[0]["Content-Type"] == "text/x.gcode"
        assert headers[0]["Print-After-Upload"] == "?0"
        assert headers[0]["Overwrite"] == "?1"

    @pytest.mark.asyncio
    async def test_streams_bgcode_as_binary_without_auto_start(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "plate.bgcode"
        body = b"G1 X1\n" * 200_000
        block = struct.pack("<HHI", 1, 0, len(body)) + struct.pack("<H", 2) + body
        payload = b"GCDE" + struct.pack("<IH", 1, 0) + block
        source.write_bytes(payload)
        received: list[tuple[httpx.Headers, bytes]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/storage":
                return httpx.Response(404)
            assert request.method == "PUT"
            received.append((request.headers, request.content))
            return httpx.Response(201)

        await make_client(handler).upload(source, "jobs/plate.bgcode")

        headers, uploaded = received[0]
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["Print-After-Upload"] == "?0"
        assert headers["Content-Length"] == str(len(payload))
        assert uploaded == payload

    @pytest.mark.asyncio
    async def test_returns_the_printers_own_response_body(self, tmp_path: Path) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        client = make_client(
            commanding(lambda: httpx.Response(201, json={"name": "cube.gcode"}))
        )

        assert await client.upload(source, "cube.gcode") == {"name": "cube.gcode"}

    @pytest.mark.asyncio
    async def test_refuses_a_traversing_remote_name_before_reading_the_file(
        self, tmp_path: Path
    ) -> None:
        client = make_client(lambda _request: httpx.Response(204))

        with pytest.raises(PrusaLinkError) as error:
            await client.upload(tmp_path / "missing.gcode", "../cube.gcode")

        assert error.value.code == "provider_error"


class TestStart:
    @pytest.mark.asyncio
    async def test_stops_a_start_on_a_changed_storage(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))
        with pytest.raises(PrusaLinkError) as error:
            await client.start("sample.gcode", expected_storage="usb")
        assert error.value.code == "provider_storage_changed"
        assert seen == [("GET", "/api/v1/storage")]

    @pytest.mark.asyncio
    async def test_calls_the_publication_guard_after_storage_resolution(self) -> None:
        seen: list[tuple[str, str]] = []

        async def guard() -> None:
            seen.append(("GUARD", ""))

        await make_client(recording(seen)).start("cube.gcode", before_publish=guard)

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("GUARD", ""),
            ("POST", "/api/v1/files/local/cube.gcode"),
        ]

    @pytest.mark.asyncio
    async def test_guard_refusal_prevents_the_start_post(self) -> None:
        seen: list[tuple[str, str]] = []
        refusal = ProviderError("start refused", code="stock_review_required")

        async def guard() -> None:
            raise refusal

        with pytest.raises(ProviderError) as raised:
            await make_client(recording(seen)).start("cube.gcode", before_publish=guard)

        assert raised.value is refusal
        assert seen == [("GET", "/api/v1/storage")]

    @pytest.mark.asyncio
    async def test_posts_to_the_files_own_url(self) -> None:
        seen: list[tuple[str, str]] = []

        await make_client(recording(seen)).start("folder/cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("POST", "/api/v1/files/local/folder/cube.gcode"),
        ]

    @pytest.mark.asyncio
    async def test_uses_the_available_storage_reported_by_the_printer(self) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(
            recording(
                seen,
                **{
                    "/api/v1/storage": {
                        "storage_list": [
                            {"path": "/usb", "available": True, "read_only": False}
                        ]
                    }
                },
            )
        )

        await client.start("cube.gcode")

        assert seen == [
            ("GET", "/api/v1/storage"),
            ("POST", "/api/v1/files/usb/cube.gcode"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reply", "code"),
        [
            pytest.param(
                httpx.Response(400), "provider_transport_error", id="bad-request"
            ),
            pytest.param(
                httpx.Response(401), "provider_authentication_failed", id="unauthorized"
            ),
            pytest.param(
                httpx.Response(403), "provider_authentication_failed", id="forbidden"
            ),
            pytest.param(
                httpx.Response(404), "provider_endpoint_not_supported", id="not-found"
            ),
            pytest.param(
                httpx.Response(409), "provider_transport_error", id="conflict"
            ),
        ],
    )
    async def test_preserves_an_explicit_start_refusal(
        self, reply: httpx.Response, code: str
    ) -> None:
        with pytest.raises(PrusaLinkError) as failure:
            await make_client(commanding(lambda: reply)).start("cube.gcode")

        assert failure.value.code == code

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param(httpx.Response(302), id="empty-redirect"),
            pytest.param(httpx.Response(303, json={}), id="json-redirect"),
            pytest.param(httpx.Response(307, text="Moved"), id="text-redirect"),
            pytest.param(httpx.Response(500), id="server-error"),
            pytest.param(httpx.Response(502), id="bad-gateway"),
            pytest.param(httpx.Response(503), id="unavailable"),
            pytest.param(httpx.Response(504), id="gateway-timeout"),
            pytest.param(httpx.Response(200, text="<html>Proxy</html>"), id="html"),
            pytest.param(httpx.Response(200, text='{"result":'), id="truncated-json"),
        ],
    )
    async def test_an_unreadable_start_reply_is_uncertain(
        self, reply: httpx.Response
    ) -> None:
        with pytest.raises(PrusaLinkError) as failure:
            await make_client(commanding(lambda: reply)).start("cube.gcode")

        assert failure.value.code == "dispatch_outcome_unknown"
        assert str(failure.value) == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fault", "code"),
        [
            (httpx.ConnectError, "provider_transport_error"),
            (httpx.ConnectTimeout, "provider_timeout"),
            (httpx.PoolTimeout, "provider_timeout"),
            (httpx.ProxyError, "provider_transport_error"),
            (httpx.UnsupportedProtocol, "provider_transport_error"),
            (httpx.LocalProtocolError, "provider_transport_error"),
        ],
        ids=lambda value: value if isinstance(value, str) else value.__name__,
    )
    async def test_preserves_failures_before_start_delivery(
        self, fault: type[httpx.RequestError], code: str
    ) -> None:
        with pytest.raises(PrusaLinkError) as failure:
            await make_client(commanding(failing(fault))).start("cube.gcode")

        assert failure.value.code == code

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fault",
        [
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.ReadError,
            httpx.WriteError,
            httpx.CloseError,
            httpx.RemoteProtocolError,
            httpx.DecodingError,
        ],
        ids=lambda fault: fault.__name__,
    )
    async def test_lost_start_receipt_is_uncertain(
        self, fault: type[httpx.RequestError]
    ) -> None:
        with pytest.raises(PrusaLinkError) as failure:
            await make_client(commanding(failing(fault))).start("cube.gcode")

        assert failure.value.code == "dispatch_outcome_unknown"
        assert str(failure.value) == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command", ["pause", "resume", "cancel", "delete_file", "upload"]
    )
    async def test_a_lost_reply_to_another_command_keeps_its_own_code(
        self, tmp_path: Path, command: str
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_bytes(b"G28\n")
        client = make_client(commanding(failing(httpx.ReadTimeout)))
        calls = {
            "pause": client.pause,
            "resume": client.resume,
            "cancel": client.cancel,
            "delete_file": lambda: client.delete_file("cube.gcode"),
            "upload": lambda: client.upload(source, "cube.gcode"),
        }

        with pytest.raises(PrusaLinkError) as failure:
            await calls[command]()

        assert failure.value.code == "provider_timeout"

    @pytest.mark.asyncio
    async def test_a_lost_storage_lookup_never_reaches_the_start(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.method)
            raise httpx.ReadTimeout("private upstream detail")

        async def guard() -> None:
            seen.append("GUARD")

        with pytest.raises(PrusaLinkError) as failure:
            await make_client(handler).start("cube.gcode", before_publish=guard)

        assert failure.value.code == "provider_timeout"
        assert seen == ["GET"]

    @pytest.mark.asyncio
    async def test_a_reply_lost_after_the_digest_challenge_is_uncertain(self) -> None:
        authorized: list[bool] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(204)
            authorized.append("Authorization" in request.headers)
            if authorized[-1]:
                raise httpx.ReadError("private upstream detail")
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="Prusa", nonce="abc"'},
            )

        with pytest.raises(PrusaLinkError) as failure:
            await make_client(handler, auth_mode="digest").start("cube.gcode")

        assert authorized == [False, True]
        assert failure.value.code == "dispatch_outcome_unknown"


class TestActiveJobId:
    @pytest.mark.asyncio
    async def test_reads_the_id_from_a_flat_job_response(self) -> None:
        seen: list[tuple[str, str]] = []

        await make_client(recording(seen, **{"/api/v1/job": {"id": 7}})).pause()

        assert seen == [("GET", "/api/v1/job"), ("PUT", "/api/v1/job/7/pause")]

    @pytest.mark.asyncio
    async def test_reads_the_id_from_a_nested_job_response(self) -> None:
        seen: list[tuple[str, str]] = []

        await make_client(
            recording(seen, **{"/api/v1/job": {"job": {"id": 8}}})
        ).pause()

        assert ("PUT", "/api/v1/job/8/pause") in seen

    @pytest.mark.asyncio
    async def test_percent_encodes_an_id_that_is_not_a_plain_number(self) -> None:
        seen: list[str] = []

        await make_client(recording_raw(seen, **{"/api/v1/job": {"id": "a/b"}})).pause()

        # The id lands in a URL path; an unescaped separator would address a
        # different job resource entirely.
        assert "/api/v1/job/a%2Fb/pause" in seen

    @pytest.mark.asyncio
    async def test_refuses_to_act_when_there_is_no_active_job(self) -> None:
        client = make_client(responding(**{"/api/v1/job": {}}))

        with pytest.raises(PrusaLinkError) as error:
            await client.pause()

        # Naming the cause matters: "no active job" is a state the operator
        # understands, where a 404 from a guessed URL is not.
        assert error.value.code == "provider_no_active_job"


class TestResume:
    @pytest.mark.asyncio
    async def test_puts_to_the_jobs_resume_action(self) -> None:
        seen: list[tuple[str, str]] = []

        await make_client(recording(seen, **{"/api/v1/job": {"id": 7}})).resume()

        assert ("PUT", "/api/v1/job/7/resume") in seen


class TestCancel:
    @pytest.mark.asyncio
    async def test_deletes_the_job_resource(self) -> None:
        seen: list[tuple[str, str]] = []

        await make_client(recording(seen, **{"/api/v1/job": {"id": 7}})).cancel()

        # PrusaLink has no cancel action; deleting the job is the cancel.
        assert ("DELETE", "/api/v1/job/7") in seen


class TestUnsupportedOperations:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "arguments"),
        [
            ("run_gcode", ("G28",)),
            ("emergency_stop", ()),
            ("server_config", ()),
            ("printer_config", ()),
        ],
    )
    async def test_refuses_before_opening_a_connection(
        self, method: str, arguments: tuple[Any, ...]
    ) -> None:
        seen: list[tuple[str, str]] = []
        client = make_client(recording(seen))

        with pytest.raises(PrusaLinkError) as error:
            await getattr(client, method)(*arguments)

        assert error.value.code == "operation_not_supported_for_provider"
        assert seen == []


class TestSubscribeStatus:
    @pytest.mark.asyncio
    async def test_delivers_the_current_status_once(self) -> None:
        stop = asyncio.Event()
        stop.set()
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        await make_client(
            responding(**{"/api/v1/status": {"printer": {"state": "IDLE"}}})
        ).subscribe_status(on_status, stop_event=stop)

        # PrusaLink has no push channel, so "subscribing" is one poll; the hub
        # loops. The payload handed up is the status object, not the envelope.
        assert received[0]["print_stats"]["state"] == "standby"

    @pytest.mark.asyncio
    async def test_returns_after_one_poll_when_no_stop_event_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        slept: list[float] = []

        async def record(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", record)
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        await make_client(
            responding(**{"/api/v1/status": {"printer": {"state": "IDLE"}}})
        ).subscribe_status(on_status)

        # A caller with no stop event gets one reading, then the client paces
        # itself before returning so the hub's loop cannot become a busy poll of
        # the printer. The sleep is stubbed because the alternative is a test
        # that takes two real seconds to prove a constant.
        assert len(received) == 1
        assert slept == [2.0]

    @pytest.mark.asyncio
    async def test_returns_when_the_stop_event_never_arrives(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def timeout(awaitable: Any, timeout: float) -> None:
            awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(asyncio, "wait_for", timeout)
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        await make_client(
            responding(**{"/api/v1/status": {"printer": {"state": "IDLE"}}})
        ).subscribe_status(on_status, stop_event=asyncio.Event())

        # The wait is bounded, so a stop event that is never set returns rather
        # than parking the task forever — otherwise a printer removed from the
        # hub leaks its subscriber. `wait_for` is stubbed for the same reason as
        # above: the real bound is two seconds of wall clock.
        assert len(received) == 1


class TestSubscribeSnapshots:
    @pytest.mark.asyncio
    async def test_delivers_a_typed_snapshot(self) -> None:
        stop = asyncio.Event()
        stop.set()
        received: list[PrinterSnapshot] = []

        async def on_snapshot(snapshot: PrinterSnapshot) -> None:
            received.append(snapshot)

        await make_client(
            responding(**{"/api/v1/status": {"printer": {"state": "IDLE"}}})
        ).subscribe_snapshots(on_snapshot, stop_event=stop)

        assert received[0].state == "standby"


class TestCapabilities:
    def test_satisfies_the_neutral_printer_protocol(self) -> None:
        client = PrusaLinkFactory().build(
            PrusaLinkConfig("http://prusa.local", "api_key", api_key=API_KEY)
        )

        assert isinstance(client, PrinterClient)


class TestPrusaLinkFactory:
    def test_builds_a_prusalink_client(self) -> None:
        config = PrusaLinkConfig("http://prusa.local", "api_key", api_key=API_KEY)

        client = PrusaLinkFactory().build(config)

        assert isinstance(client, PrusaLinkClient)
        assert client.config is config

    def test_passes_injected_transport_settings_through_to_the_client(self) -> None:
        transport = httpx.MockTransport(lambda _request: httpx.Response(204))

        client = PrusaLinkFactory(timeout=3.0, transport=transport).build(
            PrusaLinkConfig("http://prusa.local", "api_key", api_key=API_KEY)
        )

        assert client.transport is transport
        assert client.timeout == 3.0

    def test_advertises_the_capabilities_before_building_a_client(self) -> None:
        assert PrusaLinkFactory().capabilities is PRUSALINK_CAPABILITIES

    def test_refuses_a_configuration_for_another_provider(self) -> None:
        with pytest.raises(ProviderError) as error:
            PrusaLinkFactory().build(OctoPrintConfig("http://octoprint.local", "key"))

        assert error.value.code == "provider_config_mismatch"
