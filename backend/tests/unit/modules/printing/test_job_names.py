"""The name a person reads for a print job, from its file or its printer."""

from __future__ import annotations

import pytest

from app.db.models import FileType, PrintJob
from app.modules.printing.job_names import (
    JobFile,
    delivers,
    display_name,
    reported_name,
)

SHA = "0123456789ab"


def _job(remote_filename: str, plate_index: int | None = None) -> PrintJob:
    return PrintJob(
        file_id=7,
        model_id=1,
        remote_filename=remote_filename,
        plate_index=plate_index,
    )


def _file(name: str | None) -> JobFile:
    return JobFile(FileType.GCODE, name)


class TestDisplayName:
    @pytest.mark.parametrize(
        ("remote", "plate", "original", "expected"),
        [
            pytest.param(
                f"0.2mm_PLA__vault-f7-{SHA}.gcode",
                None,
                "花盆_0.2mm_PLA.gcode",
                "花盆_0.2mm_PLA.gcode",
                id="chinese",
            ),
            pytest.param(
                f"print-plate-2__vault-f7-{SHA}.gcode",
                2,
                "书架.3mf",
                "书架-plate-2.gcode",
                id="plate",
            ),
            pytest.param(
                f"cube__vault-f7-{SHA}.gcode", None, None, "cube.gcode", id="hidden"
            ),
            pytest.param(
                f"cube__vault-f8-{SHA}.gcode",
                None,
                "花盆.gcode",
                "cube.gcode",
                id="another-revision",
            ),
            pytest.param(
                "Calibration/bed.gcode",
                None,
                "花盆.gcode",
                "Calibration/bed.gcode",
                id="started-at-the-printer",
            ),
        ],
    )
    def test_names_the_file_it_delivered(
        self, remote, plate, original, expected
    ) -> None:
        assert display_name(_job(remote, plate), _file(original)) == expected

    def test_keeps_the_delivery_name_without_a_file(self) -> None:
        assert display_name(_job(f"cube__vault-f7-{SHA}.gcode"), None) == "cube.gcode"


class TestReportedName:
    def test_drops_the_delivery_marker(self) -> None:
        assert reported_name(f"cube__vault-f7-{SHA}.gcode") == "cube.gcode"


class TestDelivers:
    @pytest.mark.parametrize(
        ("reported", "expected"),
        [
            pytest.param(f"cube-plate-1__vault-f7-{SHA}.gcode", True, id="exact"),
            pytest.param(f"cube-plate-1__vault-f7-{SHA}", True, id="no-extension"),
            pytest.param(
                f"/cache/cube-plate-1__vault-f7-{SHA}.gcode", True, id="full-path"
            ),
            pytest.param(f"cube-plate-2__vault-f7-{SHA}.gcode", False, id="plate"),
            pytest.param(f"cube-plate-1__vault-f8-{SHA}.gcode", False, id="revision"),
            pytest.param("cube-plate-1.gcode", False, id="unmarked"),
        ],
    )
    def test_matches_the_same_delivery(self, reported, expected) -> None:
        job = _job(f"cube-plate-1__vault-f7-{SHA}.gcode", 1)

        assert delivers(job, reported) is expected
