"""OctoPrint's per-file print record, read as print history.

OctoPrint keeps no list of runs: each file records its success and failure
counts and its latest run. That latest run is what history import can
recover, and the counters are the printer's own total for coverage.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from printstash_core.printers.history import RunOutcome
from printstash_core.printers.models import OctoPrintConfig
from printstash_core.printers.octoprint import OctoPrintClient

API_KEY = "key-123"
BASE_URL = "http://history.octopi.local"


def _client(**by_path: Any) -> OctoPrintClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = by_path.get(request.url.path)
        return httpx.Response(200, json=body if body is not None else {})

    return OctoPrintClient(
        OctoPrintConfig(BASE_URL, API_KEY), transport=httpx.MockTransport(handler)
    )


def _file(name: str, last: dict[str, Any] | None, success: int, failure: int) -> dict:
    prints: dict[str, Any] = {"success": success, "failure": failure}
    if last is not None:
        prints["last"] = last
    return {"type": "machinecode", "name": name, "path": name, "prints": prints}


class TestPrintHistory:
    @pytest.mark.asyncio
    async def test_reads_the_latest_run_of_each_file(self) -> None:
        files = {
            "files": [
                _file(
                    "a.gcode",
                    {"date": 1_700_000_600.0, "success": True, "printTime": 600.0},
                    3,
                    1,
                ),
                {
                    "type": "folder",
                    "name": "parts",
                    "children": [
                        {
                            **_file(
                                "b.gcode",
                                {"date": 1_700_005_000.0, "success": False},
                                0,
                                2,
                            ),
                            "path": "parts/b.gcode",
                        }
                    ],
                },
                _file("never.gcode", None, 0, 0),
            ]
        }
        client = _client(**{"/api/files": files})

        page = await client.print_history(since=None, limit=10)

        assert [(run.filename, run.outcome) for run in page.runs] == [
            ("a.gcode", RunOutcome.COMPLETED),
            ("parts/b.gcode", RunOutcome.FAILED),
        ]
        first = page.runs[0]
        # OctoPrint stamps the end; the start is the end less the print time.
        assert first.finished_at == datetime.fromtimestamp(1_700_000_600, tz=UTC)
        assert first.started_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)
        assert first.run_id is None
        # A failure without a print time is a zero-length run at its end.
        assert page.runs[1].started_at == page.runs[1].finished_at
        # Every counted run, including the ones only counted.
        assert page.total_runs == 6
        assert page.complete is True

    @pytest.mark.asyncio
    async def test_ignores_what_is_not_a_finished_print_file(self) -> None:
        files = {
            "files": [
                "junk",
                {"type": "folder", "name": "empty", "children": None},
                {"type": "model", "name": "part.stl", "prints": {"success": 4}},
                _file("undated.gcode", {"success": True}, 1, 0),
                _file("epoch.gcode", {"date": 0, "success": True}, 1, 0),
                {"type": "machinecode", "prints": {"last": {"date": 1.0}}},
                {"type": "machinecode", "name": "odd.gcode", "prints": "many"},
            ]
        }
        client = _client(**{"/api/files": files})

        page = await client.print_history(since=None, limit=10)

        assert page.runs == ()
        assert page.total_runs == 2

    @pytest.mark.asyncio
    async def test_rejects_a_page_of_no_runs(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            await _client().print_history(since=None, limit=0)

    @pytest.mark.asyncio
    async def test_continues_after_the_cursor(self) -> None:
        files = {
            "files": [
                _file("a.gcode", {"date": 1_700_000_000.0, "success": True}, 1, 0),
                _file("b.gcode", {"date": 1_700_000_500.0, "success": True}, 1, 0),
                _file("c.gcode", {"date": 1_700_000_900.0, "success": True}, 1, 0),
            ]
        }
        client = _client(**{"/api/files": files})

        page = await client.print_history(
            since=datetime.fromtimestamp(1_700_000_000, tz=UTC), limit=1
        )

        assert [run.filename for run in page.runs] == ["b.gcode"]
        assert page.complete is False
