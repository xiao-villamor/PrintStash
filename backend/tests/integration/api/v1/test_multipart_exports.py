"""Exporting a set as one 3MF: what is offered, who may ask, what comes out."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    File,
    FileType,
    Job,
    JobKind,
    JobState,
    Model,
    MultipartExport,
    MultipartModel,
    MultipartPart,
)
from app.modules.library.multipart_export import jobs, requests
from app.modules.media import arranged_3mf
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    bearer,
    build_metadata,
    build_stored_file,
    grant_collection_role,
)
from tests.factories.manufacturing import build_multipart_model_choice
from tests.factories.meshes import box_stl, exported_items
from tests.integration.api.v1._ingest_assertions import drain_work

BED = {"bed_width_mm": 270, "bed_depth_mm": 270, "spacing_mm": 4}


@dataclass
class ASet:
    """A set in one collection, and the way tests add parts to it."""

    row: MultipartModel
    url: str
    selection: list[dict] = field(default_factory=list)

    def request(self, **changes) -> dict:
        return {"parts": self.selection, **BED, **changes}


@pytest.fixture
def collection(make_collection):
    return make_collection("Shared")


@pytest.fixture
def a_set(make_multipart_model, collection) -> ASet:
    row = make_multipart_model("Rocket", collection=collection)
    return ASet(row, f"/api/v1/multipart-models/{row.id}/export")


@pytest.fixture
def add_part(db_session, make_model, make_multipart_part, a_set, collection):
    """Add a part whose one Model holds a box of ``size`` as an STL."""

    def add(
        name: str,
        size: tuple[float, float, float] = (20, 30, 10),
        *,
        quantity: int = 1,
        data: bytes | None = None,
        filename: str | None = None,
        file_type: FileType = FileType.STL,
        measured: bool = True,
        in_collection=collection,
    ) -> tuple[MultipartPart, Model, File]:
        model = make_model(name, collection=in_collection)
        file = build_stored_file(
            db_session,
            get_backend(),
            model,
            filename=filename or f"{name}.stl",
            file_type=file_type,
            data=data if data is not None else box_stl(*size, origin=(-3, 5, 8)),
        )
        if measured:
            build_metadata(
                db_session,
                file,
                bbox_x_mm=size[0],
                bbox_y_mm=size[1],
                bbox_z_mm=size[2],
            )
        part = make_multipart_part(
            a_set.row,
            name=name,
            quantity=quantity,
            sort_order=len(a_set.selection),
        )
        build_multipart_model_choice(db_session, part, model)
        a_set.selection.append(
            {"part_id": part.id, "file_id": file.id, "quantity": quantity}
        )
        return part, model, file

    return add


@pytest.fixture
def viewer(db_session, make_user, collection):
    user = make_user()
    grant_collection_role(db_session, user, collection)
    return user


def _job(client, headers, response) -> dict:
    assert response.status_code == 202, response.text
    drain_work()
    return client.get(
        f"/api/v1/jobs/{response.json()['job_id']}", headers=headers
    ).json()


def _export(client, headers, a_set: ASet, **changes) -> dict:
    """Run an export to its end and return the Job's result."""
    job = _job(
        client,
        headers,
        client.post(a_set.url, headers=headers, json=a_set.request(**changes)),
    )
    assert job["state"] == "completed", job
    return job["result"]


def _file_url(result: dict) -> str:
    return f"/api/v1/multipart-exports/{result['export_id']}/file"


def _error(response) -> str:
    return response.json()["detail"]


@pytest.mark.usefixtures("native_3mf")
class TestExportOptions:
    def test_offers_each_part_with_its_quantity(
        self, client, auth_headers, a_set, add_part
    ):
        part, _, file = add_part("Leg", (20, 30, 10), quantity=4)

        response = client.get(a_set.url, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "parts": [
                {
                    "id": part.id,
                    "name": "Leg",
                    "quantity": 4,
                    "files": [
                        {
                            "id": file.id,
                            "model_name": "Leg",
                            "filename": "Leg.stl",
                            "width_mm": 20,
                            "depth_mm": 30,
                        }
                    ],
                    "reason": None,
                }
            ],
            "unavailable_parts": 0,
        }

    def test_offers_the_files_of_every_alternative(
        self, client, auth_headers, a_set, add_part, db_session, make_model, collection
    ):
        part, _, first = add_part("Leg")
        other = make_model("Tall leg", collection=collection)
        second = build_stored_file(
            db_session, get_backend(), other, data=box_stl(1, 1, 1)
        )
        build_multipart_model_choice(db_session, part, other, sort_order=1)

        (offered,) = client.get(a_set.url, headers=auth_headers).json()["parts"]

        assert [file["id"] for file in offered["files"]] == [first.id, second.id]

    def test_suggests_the_newest_stl_before_a_3mf(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        _, model, old = add_part("Leg")
        new = build_stored_file(db_session, get_backend(), model, data=box_stl(2, 2, 2))
        project = build_stored_file(
            db_session,
            get_backend(),
            model,
            file_type=FileType.THREE_MF,
            data=b"project",
        )

        (offered,) = client.get(a_set.url, headers=auth_headers).json()["parts"]

        assert [file["id"] for file in offered["files"]] == [
            new.id,
            old.id,
            project.id,
        ]

    def test_a_pinned_choice_offers_only_its_file(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        part, model, pinned = add_part("Leg")
        build_stored_file(db_session, get_backend(), model, data=box_stl(2, 2, 2))
        (choice,) = part_choices(db_session, part)
        choice.source_file_id = pinned.id
        db_session.add(choice)
        db_session.commit()

        (offered,) = client.get(a_set.url, headers=auth_headers).json()["parts"]

        assert [file["id"] for file in offered["files"]] == [pinned.id]

    @pytest.mark.parametrize(
        ("filename", "file_type", "reason"),
        [
            pytest.param(
                "leg.step", FileType.STEP, "unsupported_format", id="no-reader"
            ),
            pytest.param("leg.gcode", FileType.GCODE, "no_mesh", id="only-gcode"),
        ],
    )
    def test_says_why_a_part_cannot_be_exported(
        self, client, auth_headers, a_set, add_part, filename, file_type, reason
    ):
        add_part("Leg", filename=filename, file_type=file_type, data=b"x")

        (offered,) = client.get(a_set.url, headers=auth_headers).json()["parts"]

        assert (offered["files"], offered["reason"]) == ([], reason)

    def test_does_not_offer_a_part_in_trash(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        _, model, _ = add_part("Leg")
        model.deleted_at = utcnow()
        db_session.add(model)
        db_session.commit()

        response = client.get(a_set.url, headers=auth_headers).json()

        assert response == {"parts": [], "unavailable_parts": 1}

    def test_does_not_offer_a_model_hidden_from_the_user(
        self, client, a_set, add_part, viewer, make_collection
    ):
        add_part("Leg")
        add_part("Secret", in_collection=make_collection("Private"))

        response = client.get(a_set.url, headers=bearer(viewer))

        assert [part["name"] for part in response.json()["parts"]] == ["Leg"]
        assert response.json()["unavailable_parts"] == 1
        assert "Secret" not in response.text

    def test_the_reads_do_not_grow_with_the_set(
        self, client, a_set, add_part, viewer, sql_statements
    ):
        counts = []
        for size in (2, 20):
            while len(a_set.selection) < size:
                add_part(f"Part {len(a_set.selection)}", data=b"x")
            with sql_statements.recording():
                response = client.get(a_set.url, headers=bearer(viewer))
            assert len(response.json()["parts"]) == size
            counts.append(sql_statements.count)

        assert counts[0] == counts[1]


def part_choices(session, part):
    from app.db.models import MultipartModelChoice

    return session.exec(
        select(MultipartModelChoice).where(
            MultipartModelChoice.multipart_part_id == part.id
        )
    ).all()


class TestExportAccess:
    @pytest.mark.parametrize("method", ["options", "plan", "create"])
    @pytest.mark.usefixtures("native_3mf")
    def test_refuses_a_user_who_cannot_see_the_set(
        self, client, a_set, add_part, make_user, db_session, method
    ):
        add_part("Leg")
        headers = bearer(make_user())

        response = {
            "options": lambda: client.get(a_set.url, headers=headers),
            "plan": lambda: client.post(
                f"{a_set.url}/plan", headers=headers, json=a_set.request()
            ),
            "create": lambda: client.post(
                a_set.url, headers=headers, json=a_set.request()
            ),
        }[method]()

        assert response.status_code == 403
        assert db_session.exec(select(MultipartExport)).all() == []

    @pytest.mark.usefixtures("native_3mf")
    def test_requires_a_session(self, client, a_set):
        assert client.get(a_set.url).status_code == 401

    @pytest.mark.usefixtures("native_3mf")
    def test_refuses_a_file_of_a_hidden_model(
        self, client, a_set, add_part, viewer, make_collection
    ):
        add_part("Secret", in_collection=make_collection("Private"))

        response = client.post(a_set.url, headers=bearer(viewer), json=a_set.request())

        assert response.status_code == 422
        assert _error(response) == "multipart_export_file_unavailable"

    @pytest.mark.usefixtures("native_3mf")
    def test_refuses_a_file_that_is_not_in_the_part(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        add_part("Base")
        a_set.selection[0]["file_id"] = a_set.selection.pop()["file_id"]

        response = client.post(a_set.url, headers=auth_headers, json=a_set.request())

        assert _error(response) == "multipart_export_file_unavailable"

    @pytest.mark.usefixtures("without_native_3mf")
    def test_says_when_this_installation_cannot_write_3mf(
        self, client, auth_headers, a_set
    ):
        response = client.get(a_set.url, headers=auth_headers)

        assert response.status_code == 503
        assert _error(response) == "multipart_export_unavailable"

    @pytest.mark.usefixtures("without_native_3mf")
    @pytest.mark.parametrize(
        ("signed_in", "url", "status"),
        [
            pytest.param(False, None, 401, id="nobody"),
            pytest.param(
                True, "/api/v1/multipart-models/999999/export", 404, id="unknown-set"
            ),
        ],
    )
    def test_checks_access_before_it_says_so(
        self, client, auth_headers, a_set, signed_in, url, status
    ):
        response = client.get(
            url or a_set.url, headers=auth_headers if signed_in else None
        )

        assert response.status_code == status


@pytest.mark.usefixtures("native_3mf")
class TestPlanExport:
    def _plan(self, client, headers, a_set, **changes):
        return client.post(
            f"{a_set.url}/plan", headers=headers, json=a_set.request(**changes)
        )

    def test_reports_the_copies_the_bed_has_no_room_for(
        self, client, auth_headers, a_set, add_part
    ):
        big, _, _ = add_part("Big", (200, 200, 5), quantity=2)
        add_part("Small", (20, 20, 5), quantity=3)

        plan = self._plan(client, auth_headers, a_set).json()

        assert plan == {
            "placed": 4,
            "left_out": [{"part_id": big.id, "quantity": 1, "reason": "no_room"}],
            "unmeasured": [],
        }

    def test_names_a_part_larger_than_the_bed(
        self, client, auth_headers, a_set, add_part
    ):
        part, _, _ = add_part("Wing", (300, 300, 5), quantity=2)

        plan = self._plan(client, auth_headers, a_set).json()

        assert plan == {
            "placed": 0,
            "left_out": [{"part_id": part.id, "quantity": 2, "reason": "too_large"}],
            "unmeasured": [],
        }

    def test_names_a_part_whose_size_is_not_known_yet(
        self, client, auth_headers, a_set, add_part
    ):
        part, _, _ = add_part("Leg", measured=False)

        plan = self._plan(client, auth_headers, a_set).json()

        assert plan == {"placed": 0, "left_out": [], "unmeasured": [part.id]}

    def test_accepts_a_thousand_copies(self, client, auth_headers, a_set, add_part):
        add_part("Pin", (2, 2, 2), quantity=1000)

        assert self._plan(client, auth_headers, a_set).status_code == 200

    def test_refuses_more_copies_than_one_export_holds(
        self, client, auth_headers, a_set, add_part
    ):
        for name in ("Pin", "Nut"):
            add_part(name, (2, 2, 2), quantity=501)

        response = self._plan(client, auth_headers, a_set)

        assert (response.status_code, _error(response)) == (
            422,
            "multipart_export_too_many_copies",
        )

    def test_refuses_sources_larger_than_one_export_reads(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        _, _, file = add_part("Leg")
        file.size_bytes = requests.MAX_SOURCE_BYTES + 1
        db_session.add(file)
        db_session.commit()

        response = self._plan(client, auth_headers, a_set)

        assert _error(response) == "multipart_export_sources_too_large"

    def test_refuses_the_same_part_twice(self, client, auth_headers, a_set, add_part):
        add_part("Leg")
        a_set.selection.append(a_set.selection[0])

        response = self._plan(client, auth_headers, a_set)

        assert _error(response) == "multipart_export_part_repeated"

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"parts": []}, id="nothing-chosen"),
            pytest.param({"bed_width_mm": 0}, id="no-bed"),
            pytest.param({"spacing_mm": -1}, id="negative-spacing"),
        ],
    )
    def test_refuses_an_impossible_request(
        self, client, auth_headers, a_set, add_part, changes
    ):
        add_part("Leg")

        assert self._plan(client, auth_headers, a_set, **changes).status_code == 422


@pytest.mark.usefixtures("native_3mf")
class TestCreateExport:
    def test_writes_named_copies_at_their_own_scale(
        self, client, a_set, add_part, viewer
    ):
        add_part("Leg", (20, 30, 10), quantity=3)
        add_part("Base <1>", (50, 40, 5))
        headers = bearer(viewer)

        result = _export(client, headers, a_set)
        download = client.get(_file_url(result), headers=headers)

        assert download.status_code == 200, download.text
        assert 'filename="Rocket.3mf"' in download.headers["content-disposition"]
        items = exported_items(download.content)
        assert sorted((item.name, item.size) for item in items) == [
            ("Base <1>", (50, 40, 5)),
            ("Leg", (20, 30, 10)),
            ("Leg", (20, 30, 10)),
            ("Leg", (20, 30, 10)),
        ]
        assert result["left_out"] == []

    def test_names_a_partial_export_apart_from_the_whole_set(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg", quantity=3)
        add_part("Base")

        result = _export(client, auth_headers, a_set, parts=a_set.selection[:1])
        download = client.get(_file_url(result), headers=auth_headers)

        name = "Rocket - 1 of 2 parts, 3 pieces.3mf"
        assert result["filename"] == name
        assert f'filename="{name}"' in download.headers["content-disposition"]
        assert (result["placed_pieces"], result["requested_pieces"]) == (3, 3)

    def test_names_another_quantity_apart_from_the_whole_set(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg", quantity=3)
        wanted = [{**a_set.selection[0], "quantity": 2}]

        result = _export(client, auth_headers, a_set, parts=wanted)

        assert result["filename"] == "Rocket - 2 pieces.3mf"

    def test_a_part_that_cannot_be_exported_counts_as_missing(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        add_part("Drawing", filename="Drawing.step", file_type=FileType.STEP, data=b"x")

        result = _export(client, auth_headers, a_set, parts=a_set.selection[:1])

        assert result["filename"] == "Rocket - 1 of 2 parts, 1 piece.3mf"

    def test_stands_every_copy_on_the_bed(self, client, auth_headers, a_set, add_part):
        add_part("Leg", (20, 30, 10), quantity=5)

        result = _export(client, auth_headers, a_set)
        package = client.get(_file_url(result), headers=auth_headers).content

        for item in exported_items(package):
            assert item.minimum[2] == pytest.approx(0, abs=1e-6)
            assert min(item.minimum[:2]) >= 0
            assert max(item.maximum[:2]) <= 270

    def test_leaves_the_original_untouched(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        _, model, file = add_part("Leg")
        before = get_backend().read_bytes(file.path)

        _export(client, auth_headers, a_set)

        assert get_backend().read_bytes(file.path) == before
        db_session.expire_all()
        assert db_session.exec(
            select(File.id).where(File.model_id == model.id)
        ).all() == [file.id]

    def test_lists_the_copies_the_bed_had_no_room_for(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Plate", (200, 200, 5), quantity=3)

        result = _export(client, auth_headers, a_set)
        package = client.get(_file_url(result), headers=auth_headers).content

        assert result["left_out"] == [
            {"part": "Plate", "quantity": 2, "reason": "no_room"}
        ]
        assert len(exported_items(package)) == 1

    def test_reports_the_parts_it_could_not_write(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        add_part("Broken", data=b"not a mesh", measured=False)
        add_part("Wing", (300, 300, 5), measured=False)

        result = _export(client, auth_headers, a_set)

        assert result["left_out"] == [
            {"part": "Broken", "quantity": 1, "reason": "unreadable"},
            {"part": "Wing", "quantity": 1, "reason": "too_large"},
        ]

    def test_fails_when_nothing_can_be_written(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Broken", data=b"not a mesh", measured=False)

        job = _job(
            client,
            auth_headers,
            client.post(a_set.url, headers=auth_headers, json=a_set.request()),
        )

        assert (job["state"], job["error"]) == (
            "failed",
            "multipart_export_nothing_fits",
        )

    def test_refuses_a_request_that_cannot_fit(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Wing", (300, 300, 5))

        response = client.post(a_set.url, headers=auth_headers, json=a_set.request())

        assert _error(response) == "multipart_export_nothing_fits"

    def test_a_second_click_joins_the_running_job(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")

        first, second = (
            client.post(a_set.url, headers=auth_headers, json=a_set.request()).json()
            for _ in range(2)
        )

        assert first["job_id"] == second["job_id"]
        assert len(_export_jobs(db_session)) == 1

    def test_the_same_request_returns_the_file_it_still_keeps(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")
        result = _export(client, auth_headers, a_set)

        again = client.post(a_set.url, headers=auth_headers, json=a_set.request())

        assert again.json()["state"] == "completed"
        assert _export(client, auth_headers, a_set) == result
        assert len(_export_jobs(db_session)) == 1

    def test_writes_again_when_the_kept_file_is_gone(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        result = _export(client, auth_headers, a_set)
        shutil.rmtree(requests.directory(result["export_id"]))

        assert _export(client, auth_headers, a_set) == result
        assert client.get(_file_url(result), headers=auth_headers).status_code == 200

    def test_fails_when_access_is_lost_before_the_job_runs(
        self, client, auth_headers, a_set, add_part, viewer, db_session
    ):
        _, model, _ = add_part("Leg")
        headers = bearer(viewer)
        accepted = client.post(a_set.url, headers=headers, json=a_set.request())
        model.collection_id = None
        db_session.add(model)
        db_session.commit()

        job = _job(client, headers, accepted)

        assert (job["state"], job["error"]) == (
            "failed",
            "multipart_export_file_unavailable",
        )

    def test_says_when_the_selection_is_too_large_for_the_server(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        _overlay["mesh_prepared_max_mb"] = 1

        job = _job(
            client,
            auth_headers,
            client.post(a_set.url, headers=auth_headers, json=a_set.request()),
        )

        assert (job["state"], job["error"]) == (
            "failed",
            "multipart_export_too_large_for_server",
        )

    def test_a_worker_that_stops_fails_the_export(
        self, client, auth_headers, a_set, add_part, monkeypatch
    ):
        add_part("Leg")

        def stopped(*_args, **_kwargs):
            raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)

        monkeypatch.setattr(arranged_3mf, "measure", stopped)

        job = _job(
            client,
            auth_headers,
            client.post(a_set.url, headers=auth_headers, json=a_set.request()),
        )

        assert (job["state"], job["error"]) == ("failed", "multipart_export_failed")


def _export_jobs(session) -> list[Job]:
    return list(
        session.exec(select(Job).where(Job.kind == JobKind.LIBRARY_MULTIPART_EXPORT))
    )


@pytest.mark.usefixtures("native_3mf")
class TestDownloadExport:
    @pytest.fixture
    def exported(self, client, a_set, add_part, viewer):
        add_part("Leg")
        return _export(client, bearer(viewer), a_set)

    @pytest.fixture
    def row(self, exported, db_session) -> MultipartExport:
        return db_session.get(MultipartExport, exported["export_id"])

    def test_hides_the_export_from_another_user(
        self, client, exported, make_user, db_session, collection
    ):
        other = make_user()
        grant_collection_role(db_session, other, collection)

        response = client.get(_file_url(exported), headers=bearer(other))

        assert response.status_code == 404

    def test_requires_a_session(self, client, exported):
        assert client.get(_file_url(exported)).status_code == 401

    def test_is_gone_once_it_expires(self, client, exported, row, viewer, db_session):
        row.expires_at = utcnow() - timedelta(seconds=1)
        db_session.add(row)
        db_session.commit()

        response = client.get(_file_url(exported), headers=bearer(viewer))

        assert (response.status_code, _error(response)) == (
            410,
            "multipart_export_expired",
        )

    def test_is_gone_once_a_model_is_hidden_from_its_owner(
        self, client, exported, viewer, db_session, make_collection
    ):
        model = db_session.exec(select(Model).where(Model.name == "Leg")).one()
        model.collection_id = make_collection("Private").id
        db_session.add(model)
        db_session.commit()

        response = client.get(_file_url(exported), headers=bearer(viewer))

        assert response.status_code == 410

    def test_is_refused_once_the_set_is_hidden_from_its_owner(
        self, client, exported, viewer, db_session, a_set, make_collection
    ):
        a_set.row.collection_id = make_collection("Private").id
        db_session.add(a_set.row)
        db_session.commit()

        response = client.get(_file_url(exported), headers=bearer(viewer))

        assert response.status_code == 403


@pytest.mark.usefixtures("native_3mf")
class TestExportLifetime:
    def test_cleanup_removes_an_expired_export(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")
        result = _export(client, auth_headers, a_set)
        row = db_session.get(MultipartExport, result["export_id"])
        row.expires_at = utcnow()
        db_session.add(row)
        db_session.commit()

        assert jobs.remove_expired() == 1

        assert not requests.directory(result["export_id"]).exists()
        assert db_session.exec(select(MultipartExport.id)).all() == []

    def test_cleanup_keeps_an_export_that_can_be_downloaded(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        result = _export(client, auth_headers, a_set)

        assert jobs.remove_expired() == 0
        assert client.get(_file_url(result), headers=auth_headers).status_code == 200

    def test_cleanup_removes_files_whose_set_was_purged(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")
        result = _export(client, auth_headers, a_set)
        directory = requests.directory(result["export_id"])
        db_session.delete(db_session.get(MultipartExport, result["export_id"]))
        db_session.commit()

        assert jobs.remove_expired() == 0
        assert directory.exists(), "a directory this young may still be claimed"
        os.utime(directory, (0, 0))
        assert jobs.remove_expired() == 1

        assert not directory.exists()

    def test_cleanup_waits_for_an_unfinished_job(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")
        client.post(a_set.url, headers=auth_headers, json=a_set.request())
        row = db_session.exec(select(MultipartExport)).one()
        row.expires_at = utcnow() - timedelta(days=1)
        db_session.add(row)
        db_session.commit()

        assert jobs.remove_expired() == 0

    def test_only_the_newest_exports_of_a_user_are_kept(
        self, client, auth_headers, a_set, add_part, monkeypatch
    ):
        monkeypatch.setattr(requests, "MAX_KEPT_PER_USER", 1)
        add_part("Leg")
        oldest, middle = (
            _export(client, auth_headers, a_set, spacing_mm=spacing)
            for spacing in (1, 2)
        )

        _export(client, auth_headers, a_set, spacing_mm=3)

        assert client.get(_file_url(oldest), headers=auth_headers).status_code == 410
        assert client.get(_file_url(middle), headers=auth_headers).status_code == 200

    def test_a_cancelled_export_keeps_nothing(
        self, client, auth_headers, a_set, add_part, db_session
    ):
        add_part("Leg")
        accepted = client.post(a_set.url, headers=auth_headers, json=a_set.request())
        job_id = accepted.json()["job_id"]

        client.post(f"/api/v1/jobs/{job_id}/cancel", headers=auth_headers)
        drain_work()

        assert db_session.get(Job, job_id).state is JobState.CANCELLED
        assert jobs.remove_expired() == 1

    def test_a_cancelled_export_can_be_retried(
        self, client, auth_headers, a_set, add_part
    ):
        add_part("Leg")
        accepted = client.post(a_set.url, headers=auth_headers, json=a_set.request())
        job_url = f"/api/v1/jobs/{accepted.json()['job_id']}"
        client.post(f"{job_url}/cancel", headers=auth_headers)

        retried = client.post(f"{job_url}/retry", headers=auth_headers)
        drain_work()

        assert retried.status_code < 300, retried.text
        job = client.get(job_url, headers=auth_headers).json()
        assert job["state"] == "completed", job
        assert (
            client.get(_file_url(job["result"]), headers=auth_headers).status_code
            == 200
        )
