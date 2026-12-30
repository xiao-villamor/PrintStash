"""What the rest of a printed file proves when Klipper restarts under it.

Contract: a print had ended only if nothing after its running line can move the
printer, and only when the printer's own file shows exactly that part.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from printstash_core.printers.moonraker_restarts import (
    PrintedFileTracker,
    RestOfFile,
    had_printed_out,
    prints_nothing,
)

FILE_URL = "http://printer.test/server/files/gcodes/cube.gcode"
CONTENT = b"G1 X10 E1\nSAVE_CONFIG\n; settings\n"
REST = RestOfFile("cube.gcode", CONTENT.index(b"SAVE"), len(CONTENT))


def _tracker(**changes: object) -> PrintedFileTracker:
    status: dict[str, object] = {
        "state": "printing",
        "filename": "cube.gcode",
        "file_position": 90,
        "file_size": 100,
        **changes,
    }
    tracker = PrintedFileTracker()
    tracker.observe({"print_stats": status})
    return tracker


class TestPrintedFileTracker:
    def test_keeps_the_position_of_an_earlier_delta(self) -> None:
        tracker = _tracker()

        tracker.observe({"virtual_sdcard": {"file_position": 95}, "print_stats": {}})

        assert tracker.rest() == RestOfFile("cube.gcode", 95, 100)

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"state": "paused"}, id="paused"),
            pytest.param({"state": "error"}, id="halted"),
            pytest.param({"filename": ""}, id="no-file"),
            pytest.param({"file_position": None}, id="no-position"),
            pytest.param({"file_position": 0}, id="not-begun"),
            pytest.param({"file_position": 101}, id="past-the-end"),
            pytest.param({"file_size": True}, id="malformed-size"),
        ],
    )
    def test_says_nothing_without_a_running_print(
        self, changes: dict[str, object]
    ) -> None:
        assert _tracker(**changes).rest() is None


class TestPrintsNothing:
    @pytest.mark.parametrize(
        "rest",
        [
            "SAVE_CONFIG\n",
            "PRINT_END ; done\n\n; layer_height = 0.2\n",
            "M104 S0\nM84\nSAVE_CONFIG\n",
            "FIRMWARE_RESTART",
        ],
    )
    def test_accepts_the_end_of_a_file(self, rest: str) -> None:
        assert prints_nothing(rest)

    @pytest.mark.parametrize(
        "rest",
        [
            "G1 X10 E1\nSAVE_CONFIG\n",
            "g1 X10 E1\n",
            "N12 G2 X10 I5 E1\n",
            "M104 S0\nG1 X10 E1\n",
            "SAVE_CONFIG\nPRINT_ANOTHER_ONE\n",
        ],
    )
    def test_refuses_a_file_with_more_to_print(self, rest: str) -> None:
        assert not prints_nothing(rest)


class TestHadPrintedOut:
    async def _ask(self, rest: RestOfFile, answer: httpx.Response) -> bool:
        transport = httpx.MockTransport(lambda _request: answer)
        async with httpx.AsyncClient(transport=transport) as http:
            return await had_printed_out(rest, http, FILE_URL, {})

    def _part(self, content: bytes, described: str) -> httpx.Response:
        return httpx.Response(
            206, content=content, headers={"Content-Range": described}
        )

    @pytest.mark.asyncio
    async def test_reads_only_the_rest_of_the_file(self) -> None:
        asked: list[str] = []

        def serve(request: httpx.Request) -> httpx.Response:
            asked.append(request.headers["Range"])
            described = f"bytes {REST.position}-{REST.size - 1}/{REST.size}"
            return self._part(CONTENT[REST.position :], described)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
            assert await had_printed_out(REST, http, FILE_URL, {})

        assert asked == [f"bytes={REST.position}-{REST.size - 1}"]

    @pytest.mark.asyncio
    async def test_a_file_read_to_its_end_needs_no_request(self) -> None:
        refused = httpx.Response(500)

        assert await self._ask(RestOfFile("cube.gcode", 100, 100), refused)

    @pytest.mark.asyncio
    async def test_a_large_rest_is_not_downloaded(self) -> None:
        size = 2 * 1024 * 1024
        served = self._part(b"; ok\n", f"bytes 1-{size - 1}/{size}")

        assert not await self._ask(RestOfFile("cube.gcode", 1, size), served)

    @pytest.mark.asyncio
    async def test_a_server_without_ranges_proves_nothing(self) -> None:
        assert not await self._ask(REST, httpx.Response(200, content=b"; whole file\n"))

    @pytest.mark.asyncio
    async def test_a_replaced_file_proves_nothing(self) -> None:
        described = f"bytes {REST.position}-{REST.size - 1}/{REST.size + 40}"

        assert not await self._ask(
            REST, self._part(CONTENT[REST.position :], described)
        )

    @pytest.mark.parametrize(
        ("headers", "blocks_read"),
        [
            pytest.param({}, 1, id="longer-than-described"),
            pytest.param({"Content-Encoding": "gzip"}, 0, id="compressed"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_body_that_never_ends_is_not_read(
        self, headers: dict[str, str], blocks_read: int
    ) -> None:
        sent: list[int] = []

        async def endless() -> AsyncIterator[bytes]:
            for number in range(1000):
                sent.append(number)
                yield b"; more\n" * 1000

        described = f"bytes {REST.position}-{REST.size - 1}/{REST.size}"
        answer = httpx.Response(
            206, content=endless(), headers={"Content-Range": described, **headers}
        )

        assert not await self._ask(REST, answer)
        assert len(sent) == blocks_read

    @pytest.mark.asyncio
    async def test_an_unreachable_printer_proves_nothing(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
            assert not await had_printed_out(REST, http, FILE_URL, {})
