"""A user uploads an STL and downloads it as a compact canonical 3MF."""

import io
import zipfile

import pytest

from tests.e2e._jobs import settle
from tests.paths import TESTDATA_DIR


@pytest.mark.usefixtures("canonical_3mf_writer")
class TestCanonical3mf:
    @pytest.mark.asyncio
    async def test_an_uploaded_stl_downloads_as_a_compact_3mf(
        self, api, superuser_headers
    ):
        headers = superuser_headers
        source = (TESTDATA_DIR / "benchy" / "3dbenchy.stl").read_bytes()
        upload = await api.post(
            "/api/v1/ingest/model",
            headers=headers,
            files={"file": ("benchy.stl", source, "application/sla")},
        )
        assert upload.status_code == 202, upload.text
        settle()
        job = (
            await api.get(f"/api/v1/jobs/{upload.json()['job_id']}", headers=headers)
        ).json()
        assert job["state"] == "completed", job
        file_id = job["file_id"]

        accepted = await api.get(
            f"/api/v1/files/{file_id}/canonical-3mf", headers=headers
        )
        assert accepted.status_code == 202, accepted.text
        settle()
        download = await api.get(
            f"/api/v1/files/{file_id}/canonical-3mf", headers=headers
        )

        assert download.status_code == 200, download.text
        assert 'filename="benchy.3mf"' in download.headers["content-disposition"]
        # Shared vertices and Deflate make the package a fraction of the STL.
        assert len(download.content) < len(source) / 4
        package = zipfile.ZipFile(io.BytesIO(download.content))
        model = package.read("3D/3dmodel.model").decode()
        assert 'unit="millimeter"' in model
        # 552 of the STL's facets repeat a corner (two only by the sign of a
        # zero), enclose no area and are left out.
        assert model.count("<triangle ") == 225_706 - 552
        derivatives = await api.get(
            f"/api/v1/files/{file_id}/derivatives", headers=headers
        )
        states = {row["kind"]: row["state"] for row in derivatives.json()}
        assert states["canonical_3mf"] == "ready"
