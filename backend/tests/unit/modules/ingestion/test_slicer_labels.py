"""Each slicer names its source file its own way; all must read as one answer.

The label lines are copied from what the slicers write, by the source revisions
listed in ``docs/slicers.md``.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.modules.ingestion.slicer_labels import (
    SourceLabelScanner,
    native_context,
    staged_context,
)
from tests.paths import FIXTURES_DIR


def read(text: str, *, chunk: int | None = None):
    data = text.encode()
    scanner = SourceLabelScanner()
    size = chunk or len(data) or 1
    for start in range(0, len(data), size):
        scanner.update(data[start : start + size])
    return native_context(scanner.lines())


def archive(path: Path, slice_info: str, gcode: str = "G28\n", plates=(1,)) -> Path:
    with zipfile.ZipFile(path, "w") as target:
        for plate in plates:
            target.writestr(f"Metadata/plate_{plate}.gcode", gcode)
        target.writestr("Metadata/slice_info.config", slice_info)
    return path


def plate(index: int, *names: str, skipped: str = "false") -> str:
    objects = "".join(
        f'<object identify_id="{n}" name="{name}" skipped="{skipped}"/>'
        for n, name in enumerate(names)
    )
    return f'<plate><metadata key="index" value="{index}"/>{objects}</plate>'


class TestSingleSource:
    @pytest.mark.parametrize(
        "text",
        [
            "; printing object My part V2.stl id:0 copy 0\n",
            '; objects_info = {"objects":[{"name":"My part V2.stl id:0 copy 0"}]}\n',
            '; objects_info = {"objects":[{"name":"My part V2.stl","polygon":[]}]}\n',
            "M486 S0\nM486 AMy part V2.stl\n",
            'M486 S0 A"My part V2.stl"\n',
            ";MESH:My part V2.stl\n",
            ";MESH:NONMESH\n;MESH:My part V2.stl\n",
            "; printstash:source_filename = My part V2.stl\n"
            "; printstash:object_count = 1\n",
            "; printstash:input_filename = My part V2.stl\n"
            "; printstash:num_objects = 1\n",
        ],
        ids=[
            "orca-prusa-super",
            "prusa-octoprint-info",
            "prusa-firmware-info",
            "prusa-m486",
            "reprap-m486",
            "cura",
            "cura-travel",
            "marker",
            "marker-alias",
        ],
    )
    def test_names_the_source_file(self, text) -> None:
        context = read(text)

        assert (context.classification, context.source.filename) == (
            "single_object",
            "My part V2.stl",
        )

    @pytest.mark.parametrize(
        "text",
        [
            "; printing object a.stl id:0 copy 0\n; printing object a.stl id:0 copy 1\n",
            '; objects_info = {"objects":[{"name":"a.stl (Instance 1)"},'
            '{"name":"a.stl (Instance 2)"}]}\n',
            ";MESH:a.stl\n;MESH:a.stl(1)\n",
        ],
        ids=["comment", "prusa-firmware", "cura"],
    )
    def test_reads_copies_as_one_source(self, text) -> None:
        context = read(text)

        assert (context.classification, context.source.instance_count) == (
            "single_object",
            2,
        )

    def test_reads_a_label_split_between_chunks(self) -> None:
        context = read("G28\n; printing object part.stl id:0 copy 0\nG1 X1\n", chunk=3)

        assert context.source.filename == "part.stl"

    def test_reads_a_label_on_a_last_line_without_an_ending(self) -> None:
        assert read("G28\n;MESH:part.stl").source.filename == "part.stl"

    def test_reads_windows_line_endings(self) -> None:
        assert read("G28\r\n;MESH:part.stl\r\nG1\r\n").source.filename == "part.stl"

    def test_reads_a_real_orca_file(self) -> None:
        text = (FIXTURES_DIR / "real_orca_ender3_benchy.gcode").read_text()

        assert read(text).source.filename == "3dbenchy.stl"


class TestNoSingleSource:
    @pytest.mark.parametrize(
        "text",
        [
            "; printing object a.stl id:0 copy 0\n; printing object b.stl id:1 copy 0\n",
            ";MESH:a.stl\n;MESH:b.stl\n",
            "; printstash:source_filename = a.stl\n; printstash:object_count = 2\n",
            "; printstash:source_filename = a.stl\n; printstash:object_count = 1\n"
            "; printing object a.stl id:0 copy 0\n; printing object b.stl id:1 copy 0\n",
        ],
        ids=["comment", "cura", "marker", "marker-contradicted"],
    )
    def test_reads_several_objects_as_several(self, text) -> None:
        assert read(text).classification == "multi_object"

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "G28\nG1 X1\n",
            "; stop printing object a.stl id:0 copy 0\n",
            "; printing object Body1 id:0 copy 0\n",
            "; objects_info = {broken\n",
            '; objects_info = {"objects":7}\n',
            '; objects_info = {"objects":[{"name":"' + "n" * 60 + '..."}]}\n',
            "; printstash:source_filename = {input_filename}\n"
            "; printstash:object_count = 1\n",
            "; printstash:source_filename = a.stl\n",
            "; printing object a.stl id:0 copy 999999999\n",
            "; printing object " + "n" * 600 + ".stl id:0 copy 0\n",
        ],
        ids=[
            "empty",
            "unlabelled",
            "stop-only",
            "no-file-suffix",
            "broken-json",
            "wrong-json",
            "prusa-shortened",
            "unexpanded-marker",
            "marker-without-count",
            "impossible-copy",
            "too-long",
        ],
    )
    def test_claims_nothing_it_cannot_prove(self, text) -> None:
        assert read(text).classification == "unknown"

    def test_ignores_a_line_longer_than_any_label(self) -> None:
        endless = "; objects_info = " + "x" * (5 * 1024 * 1024)

        context = read(f"{endless}\n;MESH:part.stl\n", chunk=1024 * 1024)

        assert context.source.filename == "part.stl"

    def test_gives_up_on_too_many_labels(self) -> None:
        labels = "".join(f";MESH:{'n' * 400}{n}.stl\n" for n in range(12_000))

        assert read(labels, chunk=1024 * 1024).classification == "unknown"

    def test_keeps_the_count_of_many_copies(self) -> None:
        labels = "".join(f"; printing object a.stl id:0 copy {n}\n" for n in range(600))

        context = read(labels)

        assert (context.source.instance_count, context.source.object_labels) == (
            600,
            [],
        )


class TestContainers:
    def _read(self, path: Path, plate_index: int | None = None):
        return staged_context(path, "part.gcode.3mf", SourceLabelScanner(), plate_index)

    def test_reads_the_object_list_of_a_bambu_archive(self, tmp_path) -> None:
        path = archive(tmp_path / "a.3mf", f"<config>{plate(1, 'part.stl')}</config>")

        assert self._read(path).source.filename == "part.stl"

    def test_reads_only_the_plate_that_was_sent(self, tmp_path) -> None:
        plates = plate(1, "one.stl") + plate(2, "two.stl")
        path = archive(tmp_path / "a.3mf", f"<config>{plates}</config>", plates=(1, 2))

        assert self._read(path, 2).source.filename == "two.stl"

    def test_reads_every_plate_when_none_was_named(self, tmp_path) -> None:
        plates = plate(1, "one.stl") + plate(2, "two.stl")
        path = archive(tmp_path / "a.3mf", f"<config>{plates}</config>", plates=(1, 2))

        assert self._read(path).classification == "multi_object"

    def test_ignores_an_object_left_off_the_plate(self, tmp_path) -> None:
        info = f"<config>{plate(1, 'part.stl', skipped='true')}</config>"

        assert self._read(archive(tmp_path / "a.3mf", info)).source.filename is None

    def test_reads_the_original_name_behind_a_rewritten_one(self, tmp_path) -> None:
        path = archive(
            tmp_path / "a.3mf",
            f"<config>{plate(1, 'My_part.stl_id_0_copy_0')}</config>",
            "; printing object My part.stl id:0 copy 0\n",
        )

        assert self._read(path).source.filename == "My part.stl"

    def test_reads_a_rewritten_name_when_the_toolpath_has_none(self, tmp_path) -> None:
        path = archive(
            tmp_path / "a.3mf", f"<config>{plate(1, 'part.stl_id_0_copy_0')}</config>"
        )

        assert self._read(path).source.filename == "part.stl"

    def test_claims_nothing_about_a_broken_archive(self, tmp_path) -> None:
        path = tmp_path / "broken.3mf"
        path.write_bytes(b"not a zip")

        assert self._read(path).classification == "unknown"

    def test_reads_a_real_binary_file(self) -> None:
        path = FIXTURES_DIR / "bgcode" / "prusaslicer.bgcode"

        context = staged_context(path, path.name, SourceLabelScanner(), None)

        assert (context.source.object_count, context.source.object_labels[0].name) == (
            1,
            "Shape-Box",
        )
