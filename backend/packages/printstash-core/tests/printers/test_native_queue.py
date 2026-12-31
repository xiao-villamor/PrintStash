"""Native LAN writes stay bounded to the selected job and printer."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext

import httpx
import pytest

from printstash_core.printers import duet, native_queue
from printstash_core.printers.models import (
    CrealityLanConfig,
    DuetConfig,
    FlashForgeConfig,
    ProviderError,
    Raise3DConfig,
    UltiMakerConfig,
)
from printstash_core.printers.native_queue import NativeQueue

URL = "http://printer.local"
FLASH = FlashForgeConfig(URL, "TEST-5M", "pairing-1")
DUET = DuetConfig(URL)
RAISE = Raise3DConfig(URL, "secret")
UM = UltiMakerConfig(URL)


class AcceptingFlashForge:
    """Accepts every start, then shows these readings; None is a lost reply."""

    def __init__(self, *readings: tuple[str, str] | None, always=None) -> None:
        self.readings = list(readings)
        self.always = always
        self.starts = 0
        self.controls: list[dict[str, str]] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/printGcode":
            self.starts += 1
            return httpx.Response(200, json={"code": 0})
        if request.url.path == "/control":
            self.controls.append(json.loads(request.content)["payload"]["args"])
            return httpx.Response(200, json={"code": 0})
        reading = self.readings.pop(0) if self.readings else self.always
        if reading is None:
            raise httpx.ReadTimeout("no answer")
        status, name = reading
        return httpx.Response(
            200,
            json={"code": 0, "detail": {"status": status, "printFileName": name}},
        )

    def queue(self) -> NativeQueue:
        return NativeQueue(FLASH, "enabled", transport=httpx.MockTransport(self.answer))


class ScriptedDuet:
    """Answers each status request with the next reading; None is a lost reply."""

    CANCELLED = "cancelled"
    NO_RESULT = "idle"

    def __init__(
        self,
        *readings: str | None,
        stuck_on: bytes | None = None,
        hangs_at: str | None = None,
        farewell: int = 204,
        reply: str = "",
    ) -> None:
        self.readings = list(readings)
        self.stuck_on = stuck_on
        self.hangs_at = hangs_at
        self.farewell = farewell
        self.reply = reply
        self.codes: list[bytes] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == self.hangs_at:
            await asyncio.Event().wait()
        match request.url.path:
            case "/machine/connect":
                return httpx.Response(200, json={"sessionKey": "test-key"})
            case "/machine/disconnect":
                return httpx.Response(self.farewell)
            case "/machine/status":
                reading = (
                    self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]
                )
                if reading is None:
                    raise httpx.ReadTimeout("no answer")
                return httpx.Response(200, json=self.model(reading))
        self.codes.append(request.content)
        if request.content == self.stuck_on:
            await asyncio.Event().wait()
        return httpx.Response(200, text=self.reply)

    def model(self, reading: str) -> dict[str, object]:
        if reading == self.NO_RESULT:
            return {"state": {"status": "idle"}, "job": {}}
        if reading == self.CANCELLED:
            job = {
                "lastFileName": "0:/gcodes/a.gcode",
                "lastDuration": 120,
                "lastFileAborted": False,
                "lastFileCancelled": True,
                "lastFileSimulated": False,
            }
            return {"state": {"status": "idle"}, "job": job}
        job = {"file": {"fileName": "0:/gcodes/a.gcode"}}
        return {"state": {"status": reading}, "job": job}

    def queue(self) -> NativeQueue:
        return NativeQueue(DUET, "enabled", transport=httpx.MockTransport(self.answer))


class TestNativeQueue:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("config", [FLASH, DUET, RAISE, UM])
    async def test_native_dispatch(self, config, tmp_path):
        calls = []

        def answer(request):
            if request.url.path == "/machine/connect":
                return httpx.Response(200, json={"sessionKey": "test-key"})
            if request.url.path == "/machine/disconnect":
                return httpx.Response(204)
            if request.url.path == "/machine/status":
                status = {2: "processing", 3: "paused", 4: "processing", 5: "paused"}
                state = status.get(len(calls), "idle")
                return httpx.Response(200, json={"state": {"status": state}})
            if request.url.path == "/v1/login":
                return httpx.Response(
                    200, json={"status": 1, "data": {"token": "abcd"}}
                )
            if request.url.path == "/v1/printer/runningstatus":
                return httpx.Response(
                    200, json={"status": 1, "data": {"running_status": "idle"}}
                )
            if (
                request.url.path == "/api/v1/print_job/state"
                and request.method == "GET"
            ):
                state = "paused" if len(calls) == 2 else "printing"
                return httpx.Response(200, json=state)
            if request.url.path == "/detail":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "detail": {
                            "status": {
                                2: "heating",
                                3: "pause",
                                4: "printing",
                                5: "cancel",
                            }[len(calls)],
                            "printFileName": "cube.gcode",
                        },
                    },
                )
            calls.append(request)
            if config == DUET:
                assert request.headers["X-Session-Key"] == "test-key"
                if request.method == "PUT":
                    return httpx.Response(201)
                reply = {
                    b"M25": "Printing paused at X1.0 Y1.0 Z1.0",
                    b"M24": "Printing resumed",
                    b"M0": "",
                }.get(
                    request.content, "File 0:/gcodes/cube.gcode selected for printing"
                )
                return httpx.Response(200, text=reply)
            if config == RAISE:
                assert request.url.params["token"] == "abcd"
                return httpx.Response(200, json={"status": 1})
            if config == UM:
                return (
                    httpx.Response(
                        201, json={"uuid": "074afae6-eb53-44d1-80fe-d21bcecb1fd2"}
                    )
                    if request.method == "POST"
                    else httpx.Response(204)
                )
            return httpx.Response(200, json={"code": 0})

        queue = NativeQueue(
            config, "id:password", transport=httpx.MockTransport(answer)
        )
        path = tmp_path / "cube.gcode"
        path.write_bytes(b"G28")
        if config == UM:
            await queue.submit(path, path.name)
        else:
            await queue.upload(path, path.name)
            assert len(calls) == 1
            await queue.start(path.name)
        assert b"G28" in calls[0].content
        await queue.pause()
        await queue.resume()
        await queue.cancel()
        routes = [req.url.path for req in calls]
        if config == FLASH:
            assert routes == ["/uploadGcode", "/printGcode"] + ["/control"] * 3
            assert calls[0].headers["printNow"] == "false"
            assert json.loads(calls[1].content)["fileName"] == path.name
            assert [
                json.loads(r.content)["payload"]["args"]["action"] for r in calls[2:]
            ] == ["pause", "continue", "cancel"]
        elif config == DUET:
            assert (
                routes == ["/machine/file/0:/gcodes/cube.gcode"] + ["/machine/code"] * 5
            )
            assert [r.content for r in calls[1:]] == [
                b'M32 "0:/gcodes/cube.gcode"',
                b"M25",
                b"M24",
                b"M25",
                b"M0",
            ]
        elif config == RAISE:
            assert (
                routes
                == ["/v1/fileops/upload", "/v1/job/newjob/set"]
                + ["/v1/job/currentjob/set"] * 3
            )
            assert calls[0].content.index(b'name="desc"') < calls[0].content.index(
                b'name="file"'
            )
            assert json.loads(calls[1].content) == {"file_path": "Local/cube.gcode"}
            assert [json.loads(r.content)["operate"] for r in calls[2:]] == [
                "pause",
                "resume",
                "stop",
            ]
        else:
            assert routes == ["/api/v1/print_job"] + ["/api/v1/print_job/state"] * 3
            assert [json.loads(r.content) for r in calls[1:]] == [
                {"target": "pause"},
                {"target": "print"},
                {"target": "abort"},
            ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name",
        ["../a.gcode", 'x"\nM112.gcode', "x.gcode;M0.gcode", "a.bgcode", "/a.gcode"],
    )
    async def test_rejects_bad_names(self, name):
        queue = NativeQueue(
            DUET,
            "enabled",
            transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request")),
        )
        with pytest.raises(ProviderError):
            await queue.start(name)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["timeout", "redirect", "invalid", "rejected"])
    async def test_uncertain_start(self, mode):
        calls = []

        def answer(request):
            calls.append(request)
            if mode == "timeout":
                raise httpx.ReadTimeout("secret")
            if mode == "redirect":
                return httpx.Response(307, headers={"location": "http://other"})
            return httpx.Response(200, json={"code": False if mode == "invalid" else 2})

        queue = NativeQueue(FLASH, "enabled", transport=httpx.MockTransport(answer))
        with pytest.raises(ProviderError) as error:
            await queue.start("part.gcode")
        assert error.value.code == (
            "provider_command_rejected"
            if mode == "rejected"
            else "dispatch_outcome_unknown"
        )
        assert "secret" not in str(error.value)
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_transfers_k1_without_start(self, tmp_path):
        calls = []

        def answer(request):
            calls.append(request)
            return httpx.Response(200)

        queue = NativeQueue(
            CrealityLanConfig("ws://printer.local:9999"),
            "enabled",
            transport=httpx.MockTransport(answer),
        )
        path = tmp_path / "cube.gcode"
        path.write_bytes(b"G28")
        await queue.upload(path, path.name)
        (request,) = calls
        assert request.method == "POST"
        assert str(request.url) == "http://printer.local/upload/cube.gcode"
        assert b'name="file"; filename="cube.gcode"' in request.content
        assert b"G28" in request.content

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("config", "body"),
        [
            (FLASH, '{"code":0,"code":0}'),
            (FLASH, "[]"),
            (FLASH, '{"code":45}'),
            (RAISE, '{"status":false}'),
            (UM, ""),
        ],
    )
    async def test_invalid_control_reply(self, config, body):
        def answer(request):
            if request.url.path == "/machine/connect":
                return httpx.Response(200, json={"sessionKey": "test-key"})
            if request.url.path == "/machine/disconnect":
                return httpx.Response(204)
            if request.url.path == "/v1/login":
                return httpx.Response(
                    200, json={"status": 1, "data": {"token": "abcd"}}
                )
            if (
                request.url.path == "/api/v1/print_job/state"
                and request.method == "GET"
            ):
                return httpx.Response(200, json="printing")
            return httpx.Response(200, text=body)

        queue = NativeQueue(
            config, "id:password", transport=httpx.MockTransport(answer)
        )
        with pytest.raises(ProviderError) as error:
            await queue.pause()
        assert error.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reply", "started"),
        [
            pytest.param("File 0:/gcodes/a.gcode selected for printing", True, id="ok"),
            pytest.param(
                "Error: File 0:/gcodes/a.gcode selected for printing\nBad command",
                True,
                id="macro-error",
            ),
            pytest.param(
                "File 0:/gcodes/b.gcode selected for printing", False, id="other-file"
            ),
            pytest.param("Error: a file is already being printed", False, id="busy"),
            pytest.param("", False, id="cancelled-code"),
        ],
    )
    async def test_reads_the_reply_to_a_duet_start(self, reply, started):
        codes = []

        def answer(request):
            match request.url.path:
                case "/machine/connect":
                    return httpx.Response(200, json={"sessionKey": "test-key"})
                case "/machine/disconnect":
                    return httpx.Response(204)
            codes.append(request.content)
            return httpx.Response(200, text=reply)

        queue = NativeQueue(DUET, "enabled", transport=httpx.MockTransport(answer))
        expectation = (
            nullcontext()
            if started
            else pytest.raises(ProviderError, match="dispatch_outcome_unknown")
        )
        with expectation:
            await queue.start("a.gcode")
        assert codes == [b'M32 "0:/gcodes/a.gcode"']

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "readings",
        [
            pytest.param([("processing", "a.gcode")], id="never-paused"),
            pytest.param(
                [("processing", "a.gcode"), ("paused", "b.gcode")], id="another-print"
            ),
        ],
    )
    async def test_a_duet_print_that_did_not_pause_is_not_cancelled(
        self, monkeypatch, readings
    ):
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        monkeypatch.setattr(native_queue, "_DUET_CONTROL_S", 0.05)
        shown, codes = list(readings), []

        def answer(request):
            match request.url.path:
                case "/machine/connect":
                    return httpx.Response(200, json={"sessionKey": "test-key"})
                case "/machine/disconnect":
                    return httpx.Response(204)
                case "/machine/status":
                    status, name = shown.pop(0) if len(shown) > 1 else shown[0]
                    job = {"file": {"fileName": f"0:/gcodes/{name}"}}
                    return httpx.Response(
                        200, json={"state": {"status": status}, "job": job}
                    )
            codes.append(request.content)
            return httpx.Response(200, text="Error: M25: refused")

        with pytest.raises(ProviderError):
            await NativeQueue(
                DUET, "enabled", transport=httpx.MockTransport(answer)
            ).cancel()
        assert codes == [b"M25"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "readings",
        [
            pytest.param(["paused", "cancelling", "cancelled"], id="closing-macro"),
            pytest.param(["paused", "idle", "cancelled"], id="late-result"),
            pytest.param(["paused", "idle", "idle"], id="no-result"),
            pytest.param(
                ["processing", None, "paused", None, "cancelled"], id="lost-readings"
            ),
        ],
    )
    async def test_a_duet_cancel_waits_for_the_end_of_the_print(
        self, monkeypatch, readings
    ):
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        device = ScriptedDuet(*readings, "off")

        await device.queue().cancel()

        assert device.readings == ["off"]
        assert device.codes[-1] == b"M0"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("readings", "stuck_on", "codes"),
        [
            pytest.param(["processing"], b"M25", [b"M25"], id="pausing"),
            pytest.param(["paused"], b"M0", [b"M0"], id="ending"),
            pytest.param(["paused", "cancelling"], None, [b"M0"], id="closing"),
        ],
    )
    async def test_a_duet_cancel_without_a_result_is_unconfirmed(
        self, monkeypatch, readings, stuck_on, codes
    ):
        device = ScriptedDuet(*readings, stuck_on=stuck_on)
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        monkeypatch.setattr(native_queue, "_DUET_CONTROL_S", 0.05)
        monkeypatch.setattr(native_queue, "_DUET_DEADLINE_S", 0.2)

        with pytest.raises(ProviderError) as error:
            async with asyncio.timeout(5):
                await device.queue().cancel()

        assert error.value.code == "printer_command_unconfirmed"
        assert device.codes == codes

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "farewell",
        [
            pytest.param({"hangs_at": "/machine/disconnect"}, id="hangs"),
            pytest.param({"farewell": 403}, id="refuses"),
        ],
    )
    @pytest.mark.parametrize(
        ("command", "readings", "code"),
        [
            pytest.param("pause", ["processing", "paused"], b"M25", id="pause"),
            pytest.param("start", ["idle"], b'M32 "0:/gcodes/a.gcode"', id="start"),
        ],
    )
    async def test_a_confirmed_duet_command_outlives_a_failed_farewell(
        self, monkeypatch, command, readings, code, farewell
    ):
        device = ScriptedDuet(
            *readings, reply="File 0:/gcodes/a.gcode selected for printing", **farewell
        )
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        monkeypatch.setattr(duet, "_FAREWELL_S", 0.05)

        async with asyncio.timeout(5):
            if command == "start":
                await device.queue().start("a.gcode")
            else:
                await device.queue().pause()

        assert device.codes == [code]

    @pytest.mark.asyncio
    async def test_an_unanswered_duet_command_stays_unconfirmed_after_a_farewell_hangs(
        self, monkeypatch
    ):
        device = ScriptedDuet(
            "processing", stuck_on=b"M25", hangs_at="/machine/disconnect"
        )
        monkeypatch.setattr(native_queue, "_DUET_DEADLINE_S", 0.05)
        monkeypatch.setattr(duet, "_FAREWELL_S", 0.05)

        with pytest.raises(ProviderError) as error:
            async with asyncio.timeout(5):
                await device.queue().pause()

        assert error.value.code == "printer_command_unconfirmed"
        assert device.codes == [b"M25"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/machine/connect", "/machine/status"])
    async def test_a_duet_that_hangs_before_a_control_receives_none(
        self, monkeypatch, path
    ):
        device = ScriptedDuet("processing", hangs_at=path)
        monkeypatch.setattr(native_queue, "_DUET_OPENING_S", 0.05)

        with pytest.raises(ProviderError) as error:
            async with asyncio.timeout(5):
                await device.queue().pause()

        assert error.value.code == "provider_transport_error"
        assert device.codes == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/v1/login", "/v1/printer/runningstatus"])
    async def test_an_unreachable_raise3d_receives_no_start(self, path):
        starts = []

        def answer(request):
            if request.url.path == path:
                raise httpx.ReadTimeout("no answer")
            if request.url.path == "/v1/login":
                return httpx.Response(
                    200, json={"status": 1, "data": {"token": "abcd"}}
                )
            starts.append(request)
            return httpx.Response(200, json={"status": 1})

        with pytest.raises(ProviderError) as error:
            await NativeQueue(
                RAISE, "enabled", transport=httpx.MockTransport(answer)
            ).start("a.gcode")
        assert error.value.code == "printer_did_not_answer"
        assert not starts

    @pytest.mark.asyncio
    async def test_requires_pairing_for_ultimaker(self):
        with pytest.raises(ProviderError, match="pairing_required"):
            await NativeQueue(UM, "").cancel()

    @pytest.mark.asyncio
    async def test_submission_needs_a_job_identifier(self, tmp_path):
        path = tmp_path / "cube.gcode"
        path.write_bytes(b"G28")
        queue = NativeQueue(
            UM,
            "id:password",
            transport=httpx.MockTransport(lambda _: httpx.Response(201, json={})),
        )
        with pytest.raises(ProviderError) as error:
            await queue.submit(path, path.name)
        assert error.value.code == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["upload", "start"])
    async def test_combined_printer_refuses_split_commands(self, operation, tmp_path):
        queue = NativeQueue(UM, "id:password")
        with pytest.raises(ProviderError) as error:
            if operation == "upload":
                await queue.upload(tmp_path / "cube.gcode", "cube.gcode")
            else:
                await queue.start("cube.gcode")
        assert error.value.code == "operation_not_supported_for_provider"

    @pytest.mark.asyncio
    async def test_split_printer_refuses_combined_start(self, tmp_path):
        with pytest.raises(ProviderError, match="unexpected_combined_start"):
            await NativeQueue(DUET, "enabled").submit(
                tmp_path / "cube.gcode", "cube.gcode"
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "readings",
        [
            pytest.param([("printing", "part.gcode")], id="at-once"),
            pytest.param([("heating", "part.gcode")], id="heating"),
            pytest.param(
                [("completed", "part.gcode"), ("busy", ""), ("printing", "part.gcode")],
                id="after-the-previous-run",
            ),
            pytest.param([None, ("printing", "part.gcode")], id="after-a-lost-reading"),
        ],
    )
    async def test_confirms_a_flashforge_start_once_it_prints(
        self, monkeypatch, readings
    ):
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        device = AcceptingFlashForge(*readings)

        await device.queue().start("part.gcode")

        assert device.starts == 1
        assert not device.readings

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reading",
        [
            pytest.param(("ready", ""), id="ignored"),
            pytest.param(("completed", "part.gcode"), id="previous-run"),
            pytest.param(("printing", "other.gcode"), id="another-file"),
            pytest.param(("printing", ""), id="unnamed"),
            pytest.param(("busy", "part.gcode"), id="busy"),
            pytest.param(None, id="unreachable"),
        ],
    )
    async def test_a_flashforge_start_never_seen_printing_is_uncertain(
        self, monkeypatch, reading
    ):
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        monkeypatch.setattr(native_queue, "_FLASHFORGE_START_S", 0.05)
        device = AcceptingFlashForge(always=reading)

        with pytest.raises(ProviderError) as error:
            await device.queue().start("part.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.starts == 1

    @pytest.mark.asyncio
    async def test_waits_for_confirmed_flashforge_state(self):
        states = iter(["printing", "pause"])

        def answer(request):
            if request.url.path == "/detail":
                return httpx.Response(
                    200, json={"code": 0, "detail": {"status": next(states)}}
                )
            return httpx.Response(200, json={"code": 0})

        await NativeQueue(
            FLASH, "enabled", transport=httpx.MockTransport(answer)
        ).pause()
        assert not list(states)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end", ["cancel", "ready"])
    async def test_confirms_a_flashforge_cancel_however_it_ends(self, monkeypatch, end):
        monkeypatch.setattr(native_queue, "_POLL_S", 0)
        device = AcceptingFlashForge(
            ("printing", "part.gcode"), ("canceling", "part.gcode"), (end, "")
        )

        await device.queue().cancel()

        assert not device.readings

    @pytest.mark.asyncio
    @pytest.mark.parametrize("resting", ["ready", "completed", "cancel"])
    async def test_cancels_nothing_on_a_flashforge_without_a_print(self, resting):
        device = AcceptingFlashForge(always=(resting, "part.gcode"))

        with pytest.raises(ProviderError) as error:
            await device.queue().cancel()

        assert error.value.code == "provider_command_rejected"
        assert device.controls == []

    @pytest.mark.asyncio
    async def test_sends_no_flashforge_cancel_without_a_reading(self):
        device = AcceptingFlashForge()

        with pytest.raises(ProviderError) as error:
            await device.queue().cancel()

        assert error.value.code == "provider_timeout"
        assert device.controls == []
