"""An export stays on disk until PrintStash has it, and not a moment longer.

The server can be off for days while the user keeps exporting, and Orca can be closed
in the middle of an upload. Neither may lose a file, and saved files may not pile up.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def clock():
    ticks = iter(range(1, 1000))
    return lambda: float(next(ticks))


@pytest.fixture
def outbox(orca, tmp_path, clock):
    return orca.plugin.outbox.Outbox(tmp_path / "outbox", clock)


@pytest.fixture
def reopened(orca, tmp_path, clock):
    """The same folder after Orca was closed and started again."""
    return lambda: orca.plugin.outbox.Outbox(tmp_path / "outbox", clock)


@pytest.fixture
def states(orca):
    return orca.plugin.outbox.State


class TestOpen:
    def test_remembers_an_export_after_a_restart(self, outbox, reopened, gcode):
        export = outbox.add(gcode, "bracket.gcode")

        assert reopened().all() == [export]

    def test_sends_an_interrupted_upload_again(self, outbox, reopened, gcode, states):
        export = outbox.add(gcode, "bracket.gcode")
        outbox.update(export.id, state=states.SENDING)

        assert reopened().get(export.id).state is states.WAITING

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param("{", id="cut-short"),
            pytest.param("[]", id="not-an-export"),
            pytest.param('{"id": "x", "state": "lost"}', id="unknown-state"),
            pytest.param('{"id": "x", "state": "saved"}', id="missing-fields"),
        ],
    )
    def test_clears_a_record_it_cannot_read(self, outbox, reopened, tmp_path, record):
        damaged = tmp_path / "outbox" / "x.json"
        damaged.write_text(record)

        assert reopened().all() == []
        assert not damaged.exists()

    def test_clears_a_copy_without_a_record(self, outbox, reopened, tmp_path):
        stray = tmp_path / "outbox" / "stray.gcode"
        stray.write_text("G28")

        reopened()

        assert not stray.exists()


class TestAdd:
    def test_copies_the_file(self, outbox, gcode):
        export = outbox.add(gcode, "bracket.gcode")
        content = gcode.read_bytes()
        gcode.unlink()

        assert outbox.file(export).read_bytes() == content

    def test_replaces_the_previous_slice_of_a_plate(self, outbox, gcode, states):
        outbox.add(gcode, "first.gcode", states.SLICED)
        newest = outbox.add(gcode, "second.gcode", states.SLICED)

        assert outbox.all() == [newest]

    def test_keeps_an_export_when_its_plate_is_sliced_again(
        self, outbox, gcode, states
    ):
        export = outbox.add(gcode, "bracket.gcode")
        sliced = outbox.add(gcode, "bracket.gcode", states.SLICED)

        assert outbox.all() == [sliced, export]

    def test_keeps_only_the_newest_slices(self, outbox, tmp_path, states):
        plates = [tmp_path / f"{number}.gcode" for number in range(6)]
        for plate in plates:
            plate.write_text("G28")
            outbox.add(plate, plate.name, states.SLICED)

        assert [export.name for export in outbox.all()] == [
            "5.gcode",
            "4.gcode",
            "3.gcode",
            "2.gcode",
        ]

    def test_forgets_the_oldest_saved_export_of_a_long_list(
        self, outbox, gcode, states
    ):
        exports = [outbox.add(gcode, f"{number}.gcode") for number in range(50)]
        for saved in exports[1:3]:
            outbox.update(saved.id, state=states.SAVED)

        outbox.add(gcode, "last.gcode")

        names = {export.name for export in outbox.all()}
        assert {export.name for export in exports} - names == {"1.gcode"}


class TestUpdate:
    def test_deletes_the_copy_once_saved(self, outbox, gcode, states):
        export = outbox.add(gcode, "bracket.gcode")

        saved = outbox.update(export.id, state=states.SAVED, model_id=7)

        assert not outbox.file(saved).exists()

    def test_ignores_an_export_that_was_removed(self, outbox, gcode, states):
        export = outbox.add(gcode, "bracket.gcode")
        outbox.remove(export.id)

        assert outbox.update(export.id, state=states.SAVED) is None


class TestRemove:
    def test_leaves_nothing_on_disk(self, outbox, gcode, tmp_path):
        outbox.remove(outbox.add(gcode, "bracket.gcode").id)

        assert list((tmp_path / "outbox").iterdir()) == []


class TestQueue:
    def test_sends_a_slice_when_asked(self, outbox, gcode, states):
        sliced = outbox.add(gcode, "bracket.gcode", states.SLICED)

        outbox.queue(sliced.id)

        assert [export.id for export in outbox.pending()] == [sliced.id]

    def test_leaves_a_saved_export_alone(self, outbox, gcode, states):
        export = outbox.add(gcode, "bracket.gcode")
        outbox.update(export.id, state=states.SAVED)

        outbox.queue(export.id)

        assert outbox.pending() == []

    def test_does_not_upload_twice_what_the_server_received(
        self, outbox, gcode, states
    ):
        export = outbox.add(gcode, "bracket.gcode")
        outbox.update(export.id, state=states.FAILED, job_id="job")

        outbox.queue(export.id)

        assert outbox.get(export.id).state is states.FILING


class TestProject:
    @pytest.fixture
    def projects(self, orca):
        return orca.plugin.outbox.Project

    def test_is_given_up_when_orca_closed_before_writing_it(
        self, outbox, reopened, gcode, projects
    ):
        export = outbox.add(gcode, "bracket.gcode", project=projects.EXPECTED)

        assert reopened().get(export.id).project is projects.NONE

    @pytest.mark.parametrize("written", [True, False])
    def test_survives_a_restart_with_its_file(
        self, outbox, reopened, gcode, projects, written
    ):
        export = outbox.add(gcode, "bracket.gcode", project=projects.READY)
        if written:
            outbox.project_file(export).write_bytes(b"project")

        again = reopened()

        kept = projects.READY if written else projects.NONE
        assert again.get(export.id).project is kept
        assert again.project_file(export).exists() is written

    @pytest.mark.parametrize("end", ["SAVED", "FAILED"])
    def test_is_deleted_once_it_is_settled(self, outbox, gcode, projects, end):
        export = outbox.add(gcode, "bracket.gcode", project=projects.READY)
        outbox.project_file(export).write_bytes(b"project")

        outbox.update(export.id, project=projects[end])

        assert not outbox.project_file(export).exists()

    def test_keeps_its_export_in_a_long_list(self, outbox, gcode, states, projects):
        owing = outbox.add(gcode, "owing.gcode", project=projects.READY)
        outbox.update(owing.id, state=states.SAVED)

        for number in range(50):
            outbox.add(gcode, f"{number}.gcode")

        assert outbox.get(owing.id) is not None

    def test_waits_for_its_gcode(self, outbox, gcode, states, projects):
        export = outbox.add(gcode, "bracket.gcode", states.SLICED)
        outbox.update(export.id, project=projects.READY)
        assert outbox.pending() == []

        outbox.update(export.id, state=states.SAVED)

        assert [owing.id for owing in outbox.pending()] == [export.id]


class TestPending:
    def test_gives_the_oldest_export_first(self, outbox, gcode):
        names = ["first.gcode", "second.gcode", "third.gcode"]
        for name in names:
            outbox.add(gcode, name)

        assert [export.name for export in outbox.pending()] == names

    def test_leaves_out_slices_nobody_asked_to_save(self, outbox, gcode, states):
        outbox.add(gcode, "bracket.gcode", states.SLICED)

        assert outbox.pending() == []
