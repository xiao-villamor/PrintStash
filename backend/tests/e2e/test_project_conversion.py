"""A user opens an uploaded OrcaSlicer project in Bambu Studio."""

import hashlib
import io
import json
import zipfile
from urllib.parse import unquote

import pytest

from tests.e2e._jobs import settle
from tests.paths import FIXTURES_DIR


@pytest.mark.usefixtures("native_3mf")
class TestProjectConversion:
    @pytest.mark.asyncio
    async def test_an_orca_project_opens_converted_in_bambu_studio(
        self, api, superuser_headers
    ):
        headers = superuser_headers
        source = (FIXTURES_DIR / "project-conversion" / "orca-2.5.3.3mf").read_bytes()
        upload = await api.post(
            "/api/v1/ingest/model",
            headers=headers,
            files={"file": ("bracket.3mf", source, "model/3mf")},
        )
        assert upload.status_code == 202, upload.text
        settle()
        job = (
            await api.get(f"/api/v1/jobs/{upload.json()['job_id']}", headers=headers)
        ).json()
        assert job["state"] == "completed", job
        file_id = job["file_id"]
        profile = (
            await api.get(f"/api/v1/files/{file_id}/project-profile", headers=headers)
        ).json()
        assert profile["profile"]["slicer"] == "orca_slicer", profile

        preparing = await api.get(
            f"/api/v1/files/{file_id}/slicer-url?slicer=bambu_studio", headers=headers
        )
        assert preparing.status_code == 202, preparing.text
        settle()
        ready = await api.get(
            f"/api/v1/files/{file_id}/slicer-url?slicer=bambu_studio", headers=headers
        )
        assert ready.status_code == 200, ready.text
        review = ready.json()
        assert "url" not in review
        assert review["target"] == "bambu_studio"
        assert any(p["status"] == "unverified" for p in review["report"]["properties"])
        digest = review["digest"]
        conversion = f"/api/v1/files/{file_id}/project-conversion"
        report = await api.get(f"{conversion}?report=true", headers=headers)
        assert report.json() == review
        blocked = await api.get(conversion, headers=headers)
        assert blocked.status_code == 409
        stale = await api.get(
            f"{conversion}?acknowledged_report={'0' * 64}", headers=headers
        )
        assert stale.status_code == 409
        downloaded = await api.get(
            f"{conversion}?acknowledged_report={digest}", headers=headers
        )
        assert downloaded.status_code == 200
        link_response = await api.get(
            f"/api/v1/files/{file_id}/slicer-url?slicer=bambu_studio&acknowledged_report={digest}",
            headers=headers,
        )
        assert link_response.status_code == 200
        link = link_response.json()
        assert link["converted_for"] == "bambu_studio"
        assert unquote(link["url"]).endswith(
            "/bracket (Converted for Bambu Studio).3mf"
        )

        # Bambu Studio fetches the link without the user's session.
        opened = await api.get(link["url"])

        assert opened.status_code == 200, opened.text
        assert opened.content == downloaded.content
        with zipfile.ZipFile(io.BytesIO(opened.content)) as project:
            embedded = project.read("Metadata/printstash_conversion.json")
            assert json.loads(embedded) == review["report"]
            assert hashlib.sha256(embedded).hexdigest() == digest
            settings = json.loads(project.read("Metadata/project_settings.config"))
        assert float(settings["skin_infill_line_width"]) == pytest.approx(0.44)
        assert settings["ensure_vertical_shell_thickness"] == "enabled"
        original_link = await api.get(
            f"/api/v1/files/{file_id}/slicer-url", headers=headers
        )
        original_url = original_link.json()["url"]
        token_url = original_url.rsplit("/", 1)[0]
        bypass = await api.get(f"{token_url}/project-conversion/bracket.3mf")
        assert bypass.status_code == 409
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert original.content == source
