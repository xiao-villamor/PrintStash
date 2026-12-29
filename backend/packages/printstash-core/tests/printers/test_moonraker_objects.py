"""One object of a Klipper print is skipped, or nothing is sent.

A skipped object cannot be brought back, so the client reads the print again before
each command. It sends the command once, for an object that this print announces, and
believes only the list that Klipper shows afterwards. The names and outlines of the
objects stay in the client: the status that PrintStash stores holds two counts.

If this file goes red, PrintStash can skip a part of another print, end a print by
skipping its last part, or say that a part was skipped when the printer still prints it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import pytest_asyncio

from printstash_core.printers.models import (
    MachineControlConflict,
    MachineControlError,
    MoonrakerConfig,
)
from printstash_core.printers.moonraker import MoonrakerClient, MoonrakerError
from printstash_core.printers.moonraker_objects import ObjectCounts

FILE = "plate.gcode"


class Klipper:
    """A printer in the middle of a print of three objects."""

    def __init__(self, address: str = "http://printer.test") -> None:
        self.status: dict[str, Any] = {
            "webhooks": {"state": "ready"},
            "print_stats": {"state": "printing", "filename": FILE},
            "exclude_object": {
                "objects": [
                    {"name": name, "center": [10.0 * index, 5], "polygon": [[0, 0]]}
                    for index, name in enumerate(("CLIP_1", "CLIP_2", "CLIP 3"))
                ],
                "excluded_objects": [],
                "current_object": "CLIP_1",
            },
        }
        self.scripts: list[str] = []
        self.obeys = True
        self.answer: httpx.Response | None = httpx.Response(200, json={"result": "ok"})
        self.client = MoonrakerClient(
            MoonrakerConfig(address),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(self._handle)
            ),
        )

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        if request.method == "GET":
            return httpx.Response(200, json={"result": {"status": self.status}})
        script = request.url.params["script"]
        self.scripts.append(script)
        if self.obeys:
            name = script.removeprefix("EXCLUDE_OBJECT NAME=").strip('"')
            self.exclude(name)
        if self.answer is None:
            raise httpx.ReadTimeout("no answer", request=request)
        return self.answer

    def exclude(self, *names: str) -> None:
        objects = self.status["exclude_object"]
        objects["excluded_objects"] = [*objects["excluded_objects"], *names]


@pytest_asyncio.fixture
async def klipper(request):
    printer = Klipper(f"http://{abs(hash(request.node.nodeid))}.test")
    yield printer
    await printer.client.aclose()


async def _refusal(klipper: Klipper, name: str = "CLIP_1", filename: str = FILE):
    with pytest.raises(MachineControlError) as refused:
        await klipper.client.skip_object(name, filename, None)
    return refused.value.reason


async def _unproven(klipper: Klipper, name: str) -> None:
    with pytest.raises(MoonrakerError, match="printer_command_outcome_unknown"):
        await klipper.client.skip_object(name, FILE, None)


class TestPrintObjects:
    @pytest.mark.asyncio
    async def test_lists_the_objects_of_the_print(self, klipper):
        klipper.exclude("CLIP_2")

        shown = await klipper.client.print_objects()

        assert shown.filename == FILE
        assert [
            (entry.name, entry.center, entry.skipped, entry.printing)
            for entry in shown.objects
        ] == [
            ("CLIP_1", (0.0, 5.0), False, True),
            ("CLIP_2", (10.0, 5.0), True, False),
            ("CLIP 3", (20.0, 5.0), False, False),
        ]

    @pytest.mark.parametrize(
        ("reading", "names"),
        [
            pytest.param(None, [], id="module-missing"),
            pytest.param({"objects": None}, [], id="unknown"),
            pytest.param({"objects": []}, [], id="unlabelled"),
            pytest.param(
                {"objects": [{"name": "A"}, {"name": "A"}, {"name": 3}, "B"]},
                ["A"],
                id="repeated-and-malformed",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_lists_only_objects_it_can_name(self, klipper, reading, names):
        klipper.status["exclude_object"] = reading
        shown = await klipper.client.print_objects()
        assert [entry.name for entry in shown.objects] == names

    @pytest.mark.parametrize("elapsed", [None, -1, 1e300, "long"])
    @pytest.mark.asyncio
    async def test_leaves_out_a_start_it_cannot_work_out(self, klipper, elapsed):
        klipper.status["print_stats"]["total_duration"] = elapsed
        assert (await klipper.client.print_objects()).started_at is None

    @pytest.mark.parametrize("center", [None, [1], ["x", 2], [True, 2]])
    @pytest.mark.asyncio
    async def test_leaves_out_a_position_it_cannot_read(self, klipper, center):
        klipper.status["exclude_object"]["objects"] = [{"name": "A", "center": center}]
        [entry] = (await klipper.client.print_objects()).objects
        assert entry.center is None

    @pytest.mark.parametrize("state", ["standby", "complete", "cancelled"])
    @pytest.mark.asyncio
    async def test_has_no_print_to_list_when_idle(self, klipper, state):
        klipper.status["print_stats"]["state"] = state
        with pytest.raises(MachineControlError) as refused:
            await klipper.client.print_objects()
        assert refused.value.reason is MachineControlConflict.NOT_PRINTING


class TestSkipObject:
    @pytest.mark.parametrize(
        ("name", "script"),
        [
            ("CLIP_1", "EXCLUDE_OBJECT NAME=CLIP_1"),
            ("CLIP 3", 'EXCLUDE_OBJECT NAME="CLIP 3"'),
            ("BOB'S_CLIP", 'EXCLUDE_OBJECT NAME="BOB\'S_CLIP"'),
        ],
    )
    @pytest.mark.parametrize("state", ["printing", "paused"])
    @pytest.mark.asyncio
    async def test_sends_one_command(self, klipper, name, script, state):
        klipper.status["print_stats"]["state"] = state
        klipper.status["exclude_object"]["objects"].append({"name": "BOB'S_CLIP"})
        await klipper.client.skip_object(name, FILE, None)
        assert klipper.scripts == [script]

    @pytest.mark.asyncio
    async def test_sends_nothing_for_an_object_already_skipped(self, klipper):
        klipper.exclude("CLIP_1")
        await klipper.client.skip_object("CLIP_1", FILE, None)
        assert klipper.scripts == []

    @pytest.mark.parametrize(
        ("section", "reading", "reason"),
        [
            pytest.param(
                "webhooks",
                {"state": "shutdown"},
                MachineControlConflict.NOT_READY,
                id="klipper-down",
            ),
            pytest.param(
                "print_stats",
                {"state": "complete", "filename": FILE},
                MachineControlConflict.NOT_PRINTING,
                id="finished",
            ),
            pytest.param(
                "print_stats",
                {"state": "printing", "filename": "other.gcode"},
                MachineControlConflict.PRINT_CHANGED,
                id="another-print",
            ),
            pytest.param(
                "print_stats",
                {"state": "printing"},
                MachineControlConflict.UNAVAILABLE,
                id="unnamed-print",
            ),
            pytest.param(
                "exclude_object",
                None,
                MachineControlConflict.OBJECT_NOT_FOUND,
                id="no-objects",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_print_it_cannot_be_sure_of(
        self, klipper, section, reading, reason
    ):
        klipper.status[section] = reading
        assert await _refusal(klipper) is reason
        assert klipper.scripts == []

    @pytest.mark.parametrize("name", ["GHOST", "clip_1", "CLIP_1\nM112"])
    @pytest.mark.asyncio
    async def test_refuses_a_name_the_print_does_not_announce(self, klipper, name):
        reason = await _refusal(klipper, name)
        assert reason is MachineControlConflict.OBJECT_NOT_FOUND
        assert klipper.scripts == []

    @pytest.mark.parametrize("name", ['A"B', "A\\", "A\nM112", "A;B", "A#B", "A*B"])
    @pytest.mark.asyncio
    async def test_refuses_an_announced_name_that_could_end_the_command(
        self, klipper, name
    ):
        klipper.status["exclude_object"]["objects"].append({"name": name})
        assert (
            await _refusal(klipper, name) is MachineControlConflict.OBJECT_NAME_UNSAFE
        )
        assert klipper.scripts == []

    @pytest.mark.parametrize(
        "elapsed",
        [pytest.param(5, id="same-file-again"), pytest.param(4000, id="another-start")],
    )
    @pytest.mark.asyncio
    async def test_refuses_another_run_of_the_same_file(self, klipper, elapsed):
        klipper.status["print_stats"]["total_duration"] = 600
        seen = (await klipper.client.print_objects()).started_at
        klipper.status["print_stats"]["total_duration"] = elapsed
        with pytest.raises(MachineControlError) as refused:
            await klipper.client.skip_object("CLIP_1", FILE, seen)
        assert refused.value.reason is MachineControlConflict.PRINT_CHANGED
        assert klipper.scripts == []

    @pytest.mark.asyncio
    async def test_skips_in_the_run_the_person_saw(self, klipper):
        klipper.status["print_stats"]["total_duration"] = 600
        seen = (await klipper.client.print_objects()).started_at
        klipper.status["print_stats"]["total_duration"] = 603
        await klipper.client.skip_object("CLIP_1", FILE, seen)
        assert len(klipper.scripts) == 1

    @pytest.mark.asyncio
    async def test_refuses_the_last_object_left(self, klipper):
        klipper.exclude("CLIP_1", "CLIP_2")
        reason = await _refusal(klipper, "CLIP 3")
        assert reason is MachineControlConflict.LAST_OBJECT
        assert klipper.scripts == []

    @pytest.mark.asyncio
    async def test_never_skips_every_object_for_people_who_act_together(self, klipper):
        results = await asyncio.gather(
            *(
                klipper.client.skip_object(name, FILE, None)
                for name in ("CLIP_1", "CLIP_2", "CLIP 3")
            ),
            return_exceptions=True,
        )
        refused = [one for one in results if isinstance(one, MachineControlError)]
        assert [one.reason for one in refused] == [MachineControlConflict.LAST_OBJECT]
        assert len(klipper.scripts) == 2


class TestOutcome:
    @pytest.mark.asyncio
    async def test_accepts_a_skip_that_shows_although_its_answer_was_lost(
        self, klipper
    ):
        klipper.answer = None
        await klipper.client.skip_object("CLIP_1", FILE, None)
        assert len(klipper.scripts) == 1

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(httpx.Response(200, json={"result": "ok"}), id="accepted"),
            pytest.param(httpx.Response(400, json={"error": {}}), id="rejected"),
            pytest.param(None, id="lost"),
        ],
    )
    @pytest.mark.asyncio
    async def test_stays_unknown_without_sending_it_again(self, klipper, answer):
        klipper.obeys, klipper.answer = False, answer
        await _unproven(klipper, "CLIP_1")
        assert len(klipper.scripts) == 1


class TestUnprovenSkip:
    """Klipper holds a command until the one before it ends, such as heating."""

    @pytest_asyncio.fixture
    async def heating(self, klipper):
        klipper.obeys, klipper.answer = False, None
        klipper.status["print_stats"]["total_duration"] = 600
        await _unproven(klipper, "CLIP_1")
        await _unproven(klipper, "CLIP_2")
        klipper.scripts.clear()
        return klipper

    @pytest.mark.asyncio
    async def test_counts_as_skipped_for_the_last_object(self, heating):
        reason = await _refusal(heating, "CLIP 3")
        assert reason is MachineControlConflict.SKIP_UNPROVEN
        assert heating.scripts == []

    @pytest.mark.asyncio
    async def test_counts_for_another_client_of_the_printer(self, heating):
        other = Klipper(heating.client.base_url)
        other.status["print_stats"]["total_duration"] = 601
        reason = await _refusal(other, "CLIP 3")
        await other.client.aclose()
        assert reason is MachineControlConflict.SKIP_UNPROVEN

    @pytest.mark.asyncio
    async def test_can_be_asked_again(self, heating):
        heating.obeys = True
        await heating.client.skip_object("CLIP_2", FILE, None)
        assert len(heating.scripts) == 1

    @pytest.mark.asyncio
    async def test_leaves_one_object_once_the_list_shows_them(self, heating):
        heating.exclude("CLIP_1", "CLIP_2")
        assert await _refusal(heating, "CLIP 3") is MachineControlConflict.LAST_OBJECT

    @pytest.mark.parametrize(
        "print_stats",
        [
            pytest.param({"filename": "other.gcode"}, id="another-file"),
            pytest.param({"total_duration": 1}, id="same-file-again"),
        ],
    )
    @pytest.mark.asyncio
    async def test_is_forgotten_with_its_print(self, heating, print_stats):
        heating.obeys = True
        heating.status["print_stats"] |= print_stats
        filename = heating.status["print_stats"]["filename"]
        await heating.client.skip_object("CLIP 3", filename, None)
        assert len(heating.scripts) == 1


class TestObjectCounts:
    def test_leaves_only_counts_in_the_status(self):
        frame = {
            "fan": {"speed": 1},
            "exclude_object": {
                "objects": [{"name": "A", "polygon": [[0, 0]]}, {"name": "B"}],
                "excluded_objects": ["B", "GHOST"],
            },
        }
        assert ObjectCounts().reduce(frame) == {
            "fan": {"speed": 1},
            "print_objects": {"count": 2, "skipped": 1},
        }

    def test_counts_again_from_the_part_that_changed(self):
        counts = ObjectCounts()
        counts.reduce({"exclude_object": {"objects": [{"name": "A"}, {"name": "B"}]}})
        skipped = counts.reduce({"exclude_object": {"excluded_objects": ["A"]}})
        cleared = counts.reduce(
            {"exclude_object": {"objects": [], "excluded_objects": []}}
        )
        assert skipped == {"print_objects": {"count": 2, "skipped": 1}}
        assert cleared == {"print_objects": {"count": 0, "skipped": 0}}

    @pytest.mark.parametrize("frame", [{}, {"exclude_object": None}])
    def test_says_nothing_for_a_printer_without_the_module(self, frame):
        assert ObjectCounts().reduce(frame) == {}

    @pytest.mark.asyncio
    async def test_counts_in_the_status_of_a_poll(self, klipper):
        klipper.exclude("CLIP_1")
        status = (await klipper.client.query_status())["result"]["status"]
        assert status["print_objects"] == {"count": 3, "skipped": 1}
        assert "exclude_object" not in status
