"""Who paused an UltiMaker, in the words of its own local API."""

from __future__ import annotations

import httpx
import pytest

from printstash_core.printers.print_stage import PrintStage
from printstash_core.printers.ultimaker import UltiMakerClient
from printstash_core.printers.ultimaker_pause import pause_stage

SOURCE_PATH = "/api/v1/print_job/pause_source"


class TestPauseStage:
    @pytest.mark.parametrize(
        ("source", "stage"),
        [
            ("gcode", PrintStage.PAUSED_BY_FILE),
            ("display", PrintStage.PAUSED_BY_USER),
            ("flowsensor", PrintStage.PAUSED_NO_FLOW),
            ("printer", PrintStage.PAUSED_BY_PRINTER),
            ("api", PrintStage.PAUSED_BY_APP),
            ("unknown", None),
            ("tomorrow", None),
            ("", None),
            (None, None),
            ({"source": "api"}, None),
        ],
    )
    def test_names_who_paused(self, source, stage):
        assert pause_stage(source) is stage


def a_printer(state: str, source: httpx.Response | Exception, asked: list[str]):
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/api/v1/printer":
            return httpx.Response(200, json={"status": "printing"})
        if request.url.path == SOURCE_PATH:
            if isinstance(source, Exception):
                raise source
            return source
        return httpx.Response(200, json={"state": state, "name": "cube.gcode"})

    return UltiMakerClient("http://127.0.0.1", transport=httpx.MockTransport(answer))


class TestQueryStatus:
    @pytest.mark.asyncio
    async def test_says_why_a_print_is_paused(self):
        asked: list[str] = []
        client = a_printer("paused", httpx.Response(200, json="flowsensor"), asked)

        stats = (await client.query_status())["result"]["status"]["print_stats"]

        assert (stats["state"], stats["stage"]) == ("paused", "paused_no_flow")
        assert asked[-1] == SOURCE_PATH

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["printing", "pausing", "resuming", "pre_print"])
    async def test_asks_only_about_a_paused_print(self, state):
        asked: list[str] = []
        client = a_printer(state, httpx.Response(200, json="api"), asked)

        stats = (await client.query_status())["result"]["status"]["print_stats"]

        assert stats["stage"] is None
        assert SOURCE_PATH not in asked

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(httpx.Response(404), id="job-gone"),
            pytest.param(httpx.Response(401), id="refused"),
            pytest.param(httpx.Response(500), id="server-error"),
            pytest.param(httpx.Response(200, text="not json"), id="damaged"),
            pytest.param(httpx.ReadTimeout("slow"), id="no-answer"),
        ],
    )
    async def test_a_missing_reason_does_not_hide_the_pause(self, source):
        client = a_printer("paused", source, [])

        stats = (await client.query_status())["result"]["status"]["print_stats"]

        assert (stats["state"], stats["stage"]) == ("paused", None)
