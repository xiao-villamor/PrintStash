"""Converting an OrcaSlicer or Bambu Studio project for the other slicer.

The converted project is an on-demand derivative, like a compact 3MF: the
first request records demand and answers 202, a Job converts in a supervised
worker, and later requests serve the project or retain why it was refused.
"Open in slicer" names the slicer; a project saved by the other one opens
converted, and anything else opens as the original.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from urllib.parse import unquote

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, Job, JobKind
from app.modules.derivatives import records
from app.modules.storage.storage_backend.runtime import get_backend
from tests.fixtures.three_mf_projects import (
    build_bambu_project,
    build_multi_plate_project,
    build_orca_project,
    build_sliced_project,
)
from tests.integration.api.v1._ingest_assertions import drain_work
from tests.paths import FIXTURES_DIR, TESTDATA_DIR

SETTINGS = "Metadata/project_settings.config"
ORCA = build_orca_project()


@pytest.fixture
def stored(make_model, make_file):
    """An Artifact of ``payload`` in the active vault."""

    def build(payload: bytes, filename: str, ftype: str = "3mf"):
        get_backend().write_bytes(payload, filename)
        return make_file(
            make_model(filename.rsplit(".", 1)[0]),
            filename=filename,
            ftype=ftype,
            path=filename,
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    return build


@pytest.fixture
def orca(stored):
    return stored(ORCA, "bracket.3mf")


@pytest.fixture
def bambu(stored):
    return stored(build_bambu_project(), "shelf.3mf")


def url(file) -> str:
    return f"/api/v1/files/{file.id}/project-conversion"


def slicer_url(file, slicer: str | None = None) -> str:
    query = f"?slicer={slicer}" if slicer is not None else ""
    return f"/api/v1/files/{file.id}/slicer-url{query}"


def acknowledged_download(client, headers, file):
    review = client.get(url(file), params={"report": True}, headers=headers)
    assert review.status_code == 200, review.text
    return client.get(
        url(file),
        params={"acknowledged_report": review.json()["digest"]},
        headers=headers,
    )


def settings_of(payload: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return json.loads(archive.read(SETTINGS))


def conversion_jobs(db_session) -> list[Job]:
    return list(
        db_session.exec(
            select(Job).where(Job.kind == JobKind.DERIVATIVES_PROJECT_CONVERSION)
        ).all()
    )


@pytest.mark.usefixtures("native_3mf")
class TestProjectConversionDownload:
    def test_records_download_demand(self, client, auth_headers, orca, db_session):
        response = client.get(url(orca), headers=auth_headers)

        db_session.refresh(orca)
        assert response.status_code == 202, response.text
        assert response.json()["kind"] == "project_conversion"
        assert response.headers["cache-control"] == "private, no-store"
        assert orca.project_conversion_requested_at is not None

    def test_serves_an_orca_project_for_bambu_studio(self, client, auth_headers, orca):
        client.get(url(orca), headers=auth_headers)
        drain_work()

        response = acknowledged_download(client, auth_headers, orca)

        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(
            "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
        )
        assert (
            "bracket%20%28Converted%20for%20Bambu%20Studio%29.3mf"
            in response.headers["content-disposition"]
        )
        settings = settings_of(response.content)
        assert float(settings["skin_infill_line_width"]) == pytest.approx(0.44)
        assert settings["ensure_vertical_shell_thickness"] == "enabled"

    def test_serves_a_bambu_project_for_orcaslicer(self, client, auth_headers, bambu):
        client.get(url(bambu), headers=auth_headers)
        drain_work()

        response = acknowledged_download(client, auth_headers, bambu)

        assert response.status_code == 200, response.text
        assert (
            "shelf%20%28Converted%20for%20OrcaSlicer%29.3mf"
            in response.headers["content-disposition"]
        )
        assert settings_of(response.content)["ensure_vertical_shell_thickness"] == (
            "ensure_all"
        )

    def test_records_the_target_slicer(self, client, auth_headers, orca, db_session):
        client.get(url(orca), headers=auth_headers)
        drain_work()
        db_session.refresh(orca)

        row = records.rows_for(db_session, orca)[DerivativeKind.PROJECT_CONVERSION]
        assert json.loads(row.output_json)["target"] == "bambu_studio"

    def test_a_ready_conversion_from_the_previous_recipe_cannot_be_served(
        self, client, auth_headers, orca, make_derivative
    ):
        storage_key = "derivatives/previous-conversion.3mf"
        get_backend().write_bytes(b"old wrong-direction output", storage_key)
        make_derivative(
            orca,
            DerivativeKind.PROJECT_CONVERSION,
            recipe_version=1,
            storage_key=storage_key,
            output_json='{"target":"orca_slicer"}',
        )

        response = client.get(url(orca), params={"report": True}, headers=auth_headers)

        assert response.status_code == 202
        drain_work()
        review = client.get(url(orca), params={"report": True}, headers=auth_headers)
        assert review.status_code == 200
        assert review.json()["target"] == "bambu_studio"

    def test_keeps_the_original_artifact(self, client, auth_headers, orca):
        client.get(url(orca), headers=auth_headers)
        drain_work()

        original = client.get(f"/api/v1/files/{orca.id}/download", headers=auth_headers)

        assert original.status_code == 200, original.text
        assert original.content == ORCA

    def test_shares_one_preparation_between_requests(
        self, client, auth_headers, orca, db_session
    ):
        first = client.get(url(orca), headers=auth_headers)
        second = client.get(url(orca), headers=auth_headers)
        drain_work()

        jobs = conversion_jobs(db_session)
        assert first.status_code == second.status_code == 202
        assert len(jobs) == 1
        assert jobs[0].attempts == 1

    @pytest.mark.parametrize(
        ("payload", "reason"),
        [
            (build_sliced_project(with_mesh=True), "sliced_project"),
            (
                build_orca_project(settings={"nozzle_diameter": ["0.4", "0.6"]}),
                "unsupported_project_setting",
            ),
            (
                build_multi_plate_project(application="PrusaSlicer-2.8.1"),
                "not_a_slicer_project",
            ),
            (
                build_bambu_project(settings={"skin_infill_line_width": "110%"}),
                "slicer_identity_ambiguous",
            ),
            (b"not a zip", "invalid_source"),
        ],
        ids=["sliced", "mixed-nozzles", "other-slicer", "ambiguous", "damaged"],
    )
    def test_retains_a_refusal(
        self, client, auth_headers, stored, db_session, payload, reason
    ):
        refused = stored(payload, "project.3mf")
        client.get(url(refused), headers=auth_headers)
        drain_work()
        first = client.get(url(refused), headers=auth_headers)
        drain_work()

        second = client.get(url(refused), headers=auth_headers)

        assert first.status_code == second.status_code == 422
        assert second.json()["detail"] == reason
        jobs = conversion_jobs(db_session)
        assert len(jobs) == 1 and jobs[0].attempts == 1
        db_session.refresh(refused)
        row = records.rows_for(db_session, refused)[DerivativeKind.PROJECT_CONVERSION]
        assert row.storage_key is None

    def test_permits_explicit_retry(
        self, client, auth_headers, orca, db_session, make_derivative
    ):
        orca.project_conversion_requested_at = utcnow()
        db_session.add(orca)
        db_session.commit()
        make_derivative(
            orca,
            DerivativeKind.PROJECT_CONVERSION,
            state=DerivativeState.FAILED,
            failure_reason="resource_limit",
            attempts=99,
        )

        accepted = client.post(
            f"/api/v1/files/{orca.id}/derivatives/project_conversion/retry",
            headers=auth_headers,
        )
        drain_work()

        assert accepted.status_code == 202, accepted.text
        assert acknowledged_download(client, auth_headers, orca).status_code == 200

    def test_refuses_formats_other_than_3mf(
        self, client, auth_headers, stored, db_session
    ):
        stl = stored(
            (TESTDATA_DIR / "Calibration Cube.stl").read_bytes(), "a.stl", "stl"
        )

        response = client.get(url(stl), headers=auth_headers)

        assert response.status_code == 404
        assert response.json()["detail"] == "unsupported_format"
        db_session.refresh(stl)
        assert stl.project_conversion_requested_at is None

    def test_honors_processing_policy(self, client, auth_headers, orca, db_session):
        from app.modules.derivatives.policy import SettingName, update

        update(db_session, {SettingName.MESH: False})

        response = client.get(url(orca), headers=auth_headers)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "derivative_group_disabled"
        db_session.refresh(orca)
        assert orca.project_conversion_requested_at is None

    def test_denies_unauthenticated_download(self, client, orca, db_session):
        response = client.get(url(orca))

        assert response.status_code == 401
        db_session.refresh(orca)
        assert orca.project_conversion_requested_at is None

    def test_denies_download_without_collection_access(
        self, client, make_model, make_file, make_collection, make_user, db_session
    ):
        from tests.factories import bearer

        private = make_file(
            make_model("private-project", collection=make_collection()),
            filename="private.3mf",
            ftype="3mf",
        )

        response = client.get(url(private), headers=bearer(make_user()))

        assert response.status_code == 403
        db_session.refresh(private)
        assert private.project_conversion_requested_at is None


@pytest.mark.usefixtures("native_3mf")
class TestOpenInSlicer:
    def ready_profile(self, client, auth_headers, file) -> None:
        """Read the project's settings evidence, as ingestion does."""
        from app.modules.derivatives import producers

        producers.derive_project_profile(file.id)
        profile = client.get(
            f"/api/v1/files/{file.id}/project-profile", headers=auth_headers
        ).json()
        assert profile["state"] == "ready", profile

    def test_the_profile_names_the_slicer_that_saved_the_project(
        self, client, auth_headers, orca
    ):
        from app.modules.derivatives import producers

        producers.derive_project_profile(orca.id)

        profile = client.get(
            f"/api/v1/files/{orca.id}/project-profile", headers=auth_headers
        )

        assert profile.json()["profile"]["slicer"] == "orca_slicer"

    @pytest.mark.parametrize("slicer", [None, "orca_slicer"])
    def test_opens_the_original_in_the_slicer_that_saved_it(
        self, client, auth_headers, orca, db_session, slicer
    ):
        self.ready_profile(client, auth_headers, orca)

        response = client.get(slicer_url(orca, slicer), headers=auth_headers)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["converted_for"] is None
        assert body["url"].endswith("/bracket.3mf")
        db_session.refresh(orca)
        assert orca.project_conversion_requested_at is None

    def test_converts_a_project_opened_in_the_other_slicer(
        self, client, auth_headers, orca
    ):
        self.ready_profile(client, auth_headers, orca)

        preparing = client.get(slicer_url(orca, "bambu_studio"), headers=auth_headers)
        drain_work()
        ready = client.get(slicer_url(orca, "bambu_studio"), headers=auth_headers)

        assert preparing.status_code == 202, preparing.text
        assert ready.status_code == 200, ready.text
        review = ready.json()
        assert "url" not in review
        assert review["target"] == "bambu_studio"
        stale = client.get(
            slicer_url(orca, "bambu_studio"),
            params={"slicer": "bambu_studio", "acknowledged_report": "stale"},
            headers=auth_headers,
        )
        assert stale.status_code == 409
        link = client.get(
            slicer_url(orca, "bambu_studio")
            + f"&acknowledged_report={review['digest']}",
            headers=auth_headers,
        )
        assert link.status_code == 200
        body = link.json()
        assert body["converted_for"] == "bambu_studio"
        assert "/project-conversion/" in body["url"]
        assert unquote(body["url"]).endswith(
            "/bracket (Converted for Bambu Studio).3mf"
        )
        # The slicer has no session: the token in the path is its access.
        download = client.get(body["url"])
        assert download.status_code == 200, download.text
        assert settings_of(download.content)["ensure_vertical_shell_thickness"] == (
            "enabled"
        )

    def test_reports_a_refused_conversion(self, client, auth_headers, stored):
        mixed = stored(
            build_orca_project(settings={"nozzle_diameter": ["0.4", "0.6"]}),
            "mixed.3mf",
        )
        self.ready_profile(client, auth_headers, mixed)
        client.get(slicer_url(mixed, "bambu_studio"), headers=auth_headers)
        drain_work()

        response = client.get(slicer_url(mixed, "bambu_studio"), headers=auth_headers)

        assert response.status_code == 422
        assert response.json()["detail"] == "unsupported_project_setting"

    def test_refuses_handoff_on_disagreeing_slicer_identity(
        self, client, auth_headers, stored
    ):
        from app.modules.derivatives import producers

        stale = FIXTURES_DIR / "project-conversion" / "orca-resaved-by-bambu.3mf"
        file = stored(stale.read_bytes(), stale.name)
        producers.derive_project_profile(file.id)

        response = client.get(slicer_url(file, "orca_slicer"), headers=auth_headers)

        assert response.status_code == 422
        assert response.json()["detail"] == "slicer_identity_ambiguous"

    def test_opens_the_original_until_the_project_is_read(
        self, client, auth_headers, orca
    ):
        response = client.get(slicer_url(orca, "bambu_studio"), headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["converted_for"] is None

    def test_opens_another_slicers_project_as_saved(self, client, auth_headers, stored):
        prusa = stored(
            build_multi_plate_project(application="PrusaSlicer-2.8.1"), "prusa.3mf"
        )
        self.ready_profile(client, auth_headers, prusa)

        response = client.get(slicer_url(prusa, "bambu_studio"), headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["converted_for"] is None

    def test_opens_a_mesh_as_saved(self, client, auth_headers, stored):
        stl = stored(
            (TESTDATA_DIR / "Calibration Cube.stl").read_bytes(), "a.stl", "stl"
        )

        response = client.get(slicer_url(stl, "bambu_studio"), headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "url": response.json()["url"],
            "converted_for": None,
        }
        assert response.json()["url"].endswith("/a.stl")

    def test_refuses_a_slicer_it_does_not_know(self, client, auth_headers, orca):
        response = client.get(slicer_url(orca, "cura"), headers=auth_headers)

        assert response.status_code == 422

    def test_the_slicer_link_waits_for_a_ready_conversion(
        self, client, auth_headers, orca
    ):
        self.ready_profile(client, auth_headers, orca)
        original = client.get(slicer_url(orca), headers=auth_headers).json()["url"]
        token = original.split("/slicer/")[1].split("/")[0]

        response = client.get(
            f"/api/v1/files/{orca.id}/slicer/{token}/project-conversion/x.3mf"
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "project_conversion_not_ready"

    def test_the_slicer_link_needs_a_token_for_this_file(
        self, client, auth_headers, orca, bambu
    ):
        token_for_bambu = (
            client.get(slicer_url(bambu), headers=auth_headers)
            .json()["url"]
            .split("/slicer/")[1]
            .split("/")[0]
        )

        response = client.get(
            f"/api/v1/files/{orca.id}/slicer/{token_for_bambu}/project-conversion/x.3mf"
        )

        assert response.status_code == 401


@pytest.mark.usefixtures("without_native_3mf")
class TestProjectConversionWithoutTheConverter:
    def test_reports_a_server_without_the_converter(
        self, client, auth_headers, orca, db_session
    ):
        response = client.get(url(orca), headers=auth_headers)

        assert response.status_code == 501
        assert response.json()["detail"] == "project_conversion_unavailable"
        db_session.refresh(orca)
        assert orca.project_conversion_requested_at is None
