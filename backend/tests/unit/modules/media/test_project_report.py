"""A conversion report is read only within its byte bound."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from app.modules.media import project_report


def _archive(report: bytes) -> ZipFile:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(project_report.REPORT_NAME, report)
    return ZipFile(buffer)


class TestRead:
    """The embedded report is parsed with its digest inside a byte bound."""

    def test_reads_a_report_with_its_digest(self):
        data = b'{"direction": "orca_to_bambu", "properties": []}'

        report, digest = project_report.read(_archive(data))

        assert report.direction == "orca_to_bambu"
        assert report.properties == []
        assert len(digest) == 64

    def test_refuses_an_oversized_report(self):
        with pytest.raises(ValueError, match="conversion_report_too_large"):
            project_report.read(_archive(b" " * (project_report.MAX_REPORT_BYTES + 1)))
