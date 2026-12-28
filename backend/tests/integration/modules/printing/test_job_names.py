"""The name a person reads for a print job, from its file or its printer."""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.db.models import File, FileType, PrintJob
from app.modules.printing.job_names import (
    JobFile,
    delivers,
    display_name,
    reported_name,
)
from tests.factories import a_gcode_artifact, build_print_job

SHA = "0123456789ab"


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Named job")


@pytest.fixture
def make_job(db_session: Session, artifact: File):
    def make(remote_filename: str, plate_index: int | None = None) -> PrintJob:
        return build_print_job(
            db_session,
            artifact,
            remote_filename=remote_filename.format(own=artifact.id, other=9_999),
            plate_index=plate_index,
        )

    return make


class TestDisplayName:
    @pytest.mark.parametrize(
        ("remote", "plate", "original", "expected"),
        [
            pytest.param(
                f"0.2mm_PLA__vault-f{{own}}-{SHA}.gcode",
                None,
                "花盆_0.2mm_PLA.gcode",
                "花盆_0.2mm_PLA.gcode",
                id="chinese",
            ),
            pytest.param(
                f"print-plate-2__vault-f{{own}}-{SHA}.gcode",
                2,
                "书架.3mf",
                "书架-plate-2.gcode",
                id="plate",
            ),
            pytest.param(
                f"cube__vault-f{{own}}-{SHA}.gcode",
                None,
                None,
                "cube.gcode",
                id="hidden",
            ),
            pytest.param(
                f"cube__vault-f{{other}}-{SHA}.gcode",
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
        self, make_job, remote, plate, original, expected
    ) -> None:
        file = JobFile(FileType.GCODE, original)

        assert display_name(make_job(remote, plate), file) == expected

    def test_keeps_the_delivery_name_without_a_file(self, make_job) -> None:
        job = make_job(f"cube__vault-f{{own}}-{SHA}.gcode")

        assert display_name(job, None) == "cube.gcode"


class TestReportedName:
    def test_drops_the_delivery_marker(self) -> None:
        assert reported_name(f"cube__vault-f7-{SHA}.gcode") == "cube.gcode"


class TestDelivers:
    @pytest.mark.parametrize(
        ("reported", "expected"),
        [
            pytest.param("cube-plate-1__vault-f{own}-{sha}.gcode", True, id="exact"),
            pytest.param("cube-plate-1__vault-f{own}-{sha}", True, id="no-extension"),
            pytest.param(
                "/cache/cube-plate-1__vault-f{own}-{sha}.gcode", True, id="full-path"
            ),
            pytest.param("cube-plate-2__vault-f{own}-{sha}.gcode", False, id="plate"),
            pytest.param("cube-plate-1__vault-f9999-{sha}.gcode", False, id="revision"),
            pytest.param("cube-plate-1.gcode", False, id="unmarked"),
        ],
    )
    def test_matches_the_same_delivery(
        self, make_job, artifact, reported, expected
    ) -> None:
        job = make_job(f"cube-plate-1__vault-f{{own}}-{SHA}.gcode", 1)

        assert delivers(job, reported.format(own=artifact.id, sha=SHA)) is expected
