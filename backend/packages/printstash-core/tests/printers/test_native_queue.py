"""Native LAN writes stay bounded to the selected job and printer."""

from __future__ import annotations

import json

import httpx
import pytest

from printstash_core.printers import native_queue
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

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/printGcode":
            self.starts += 1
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
            if request.url.path == "/v1/login":
                return httpx.Response(
                    200, json={"status": 1, "data": {"token": "abcd"}}
                )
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
                return httpx.Response(201 if request.method == "PUT" else 200)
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
                routes == ["/machine/file/0:/gcodes/cube.gcode"] + ["/machine/code"] * 4
            )
            assert [r.content for r in calls[1:]] == [
                b'M32 "0:/gcodes/cube.gcode"',
                b"M25",
                b"M24",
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
                "pause",
                "print",
                "abort",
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
            (DUET, "error"),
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
            return httpx.Response(200, text=body)

        queue = NativeQueue(
            config, "id:password", transport=httpx.MockTransport(answer)
        )
        with pytest.raises(ProviderError) as error:
            await queue.pause()
        assert error.value.code == "provider_invalid_response"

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
