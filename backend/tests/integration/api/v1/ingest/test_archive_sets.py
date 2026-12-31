"""Importing a reviewed archive as folders, guides and one Multipart Model.

A person chooses files, names and a destination once. Whatever fails on the way,
the files already stored keep their identity, a retry finishes only what is
missing, and nothing is refused at the end that could have been refused before
the first byte was written.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlmodel import select

from app.core.errors import OperationError
from app.db.models import (
    Collection,
    CollectionRole,
    Document,
    File,
    FileType,
    Job,
    Model,
    MultipartModel,
    MultipartPart,
)
from app.db.scopes import live
from app.modules.library import document_uploads, multipart_models
from tests.factories.content import binary_stl, zip_bytes
from tests.integration.api.v1._ingest_assertions import drain_work

LEFT, RIGHT, LID = (binary_stl(triangles=count) for count in (3, 5, 7))
ARCHIVE = {
    "Left/bracket.stl": LEFT,
    "Right/bracket.stl": RIGHT,
    "lid.stl": LID,
    "guide.md": b"# Assembly\n",
}


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    del local_storage


@pytest.fixture
def job(client, auth_headers):
    def read(job_id: str) -> dict:
        drain_work()
        return client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers).json()

    return read


@pytest.fixture
def review(client, auth_headers, job):
    """Upload an archive and return its inspection Job."""

    def send(members=ARCHIVE, filename="Assembly.zip") -> dict:
        response = client.post(
            "/api/v1/ingest/archive/inspect",
            headers=auth_headers,
            files={"file": (filename, zip_bytes(members), "application/zip")},
        )
        assert response.status_code == 202, response.text
        return job(response.json()["job_id"])

    return send


@pytest.fixture
def select_entries(client, auth_headers):
    def send(archive_id: str, **body):
        return client.post(
            f"/api/v1/ingest/archive/{archive_id}/select",
            headers=auth_headers,
            json=body,
        )

    return send


def _set(*parts: tuple[str, str], name="Assembly", documents=("guide.md",)) -> dict:
    return {
        "names": [entry for entry, _ in parts],
        "intake": {
            "mode": "multipart",
            "name": name,
            "parts": [{"entry_name": entry, "name": label} for entry, label in parts],
            "documents": list(documents),
        },
    }


NAMED_APART = (
    ("Left/bracket.stl", "Left bracket"),
    ("Right/bracket.stl", "Right bracket"),
    ("lid.stl", "Lid"),
)


def _imported_models(session) -> list[Model]:
    session.expire_all()
    files = session.exec(select(File).where(File.file_type == FileType.STL)).all()
    return list(
        {row.model_id: session.get(Model, row.model_id) for row in files}.values()
    )


class TestPartNames:
    @pytest.mark.parametrize("second", ["bracket", "  BRACKET "])
    def test_refuses_repeated_part_names_before_writing(
        self, db_session, review, select_entries, second
    ) -> None:
        archive_id = review()["result"]["archive_id"]
        jobs = len(db_session.exec(select(Job)).all())

        response = select_entries(
            archive_id,
            **_set(("Left/bracket.stl", "bracket"), ("Right/bracket.stl", second)),
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_part_name_duplicate"
        db_session.expire_all()
        assert len(db_session.exec(select(Job)).all()) == jobs

    def test_the_review_is_still_there_after_a_refused_name(
        self, db_session, review, select_entries, job
    ) -> None:
        archive_id = review()["result"]["archive_id"]
        select_entries(
            archive_id,
            **_set(("Left/bracket.stl", "x"), ("Right/bracket.stl", "x")),
        )

        accepted = select_entries(archive_id, **_set(*NAMED_APART))

        assert accepted.status_code == 202, accepted.text
        done = job(accepted.json()["job_id"])
        assert done["completion"] == "complete"
        names = {row.name for row in db_session.exec(select(MultipartPart)).all()}
        assert names == {"Left bracket", "Right bracket", "Lid"}

    def test_a_set_name_already_taken_gets_a_number(
        self, db_session, review, select_entries, job, make_multipart_model
    ) -> None:
        make_multipart_model(name="Assembly", slug="assembly")
        accepted = select_entries(
            review()["result"]["archive_id"], **_set(*NAMED_APART)
        )

        done = job(accepted.json()["job_id"])

        assert done["completion"] == "complete", done
        created = db_session.get(MultipartModel, done["result"]["multipart_model_id"])
        assert created.name == "Assembly (2)"

    def test_copies_of_one_piece_become_one_part_with_its_quantity(
        self, db_session, review, select_entries, job
    ) -> None:
        archive_id = review({"foot-1.stl": LEFT, "foot-2.stl": LEFT, "lid.stl": LID})[
            "result"
        ]["archive_id"]
        accepted = select_entries(
            archive_id,
            **_set(
                ("foot-1.stl", "Foot 1"),
                ("foot-2.stl", "Foot 2"),
                ("lid.stl", "Lid"),
                documents=(),
            ),
        )

        done = job(accepted.json()["job_id"])

        assert done["completion"] == "complete", done
        parts = {
            row.name: row.quantity for row in db_session.exec(select(MultipartPart))
        }
        assert parts == {"Foot 1": 2, "Lid": 1}


class TestRetryAfterTheSetFailed:
    @pytest.fixture
    def failed_set(self, review, select_entries, job, monkeypatch) -> dict:
        """Three Models and a guide are stored; the set itself is not."""

        def refuse(*_args, **_kwargs):
            raise OperationError("storage_unavailable")

        monkeypatch.setattr(
            multipart_models, "create_composition_in_transaction", refuse
        )
        accepted = select_entries(
            review()["result"]["archive_id"], **_set(*NAMED_APART)
        )
        return job(accepted.json()["job_id"])

    def test_reports_the_set_that_is_missing(self, failed_set) -> None:
        assert (failed_set["state"], failed_set["completion"]) == (
            "completed",
            "partial",
        )
        assert failed_set["succeeded"] == 4
        assert failed_set["failed_items"] == [
            {"name": "Assembly", "reason": "storage_unavailable", "retryable": True}
        ]
        assert failed_set["retryable"] is True

    def test_two_retries_end_with_one_of_everything(
        self, client, db_session, auth_headers, failed_set, job, monkeypatch
    ) -> None:
        job_id = failed_set["job_id"]
        models = {row.id for row in _imported_models(db_session)}
        folders = {row.id for row in db_session.exec(select(Collection)).all()}
        again = client.post(f"/api/v1/jobs/{job_id}/retry", headers=auth_headers)
        assert again.status_code == 200, again.text
        still_failing = job(job_id)
        assert still_failing["completion"] == "partial"
        monkeypatch.undo()

        client.post(f"/api/v1/jobs/{job_id}/retry", headers=auth_headers)

        done = job(job_id)
        assert done["completion"] == "complete", done
        assert {row.id for row in _imported_models(db_session)} == models
        assert len(models) == 3
        assert {row.id for row in db_session.exec(select(Collection)).all()} == folders
        [guide] = db_session.exec(select(Document)).all()
        [created] = db_session.exec(select(MultipartModel)).all()
        assert guide.multipart_model_id == created.id

    def test_a_finished_import_cannot_be_retried(
        self, client, auth_headers, review, select_entries, job
    ) -> None:
        accepted = select_entries(
            review()["result"]["archive_id"], **_set(*NAMED_APART)
        )
        job_id = accepted.json()["job_id"]
        assert job(job_id)["retryable"] is False

        response = client.post(f"/api/v1/jobs/{job_id}/retry", headers=auth_headers)

        assert response.status_code == 409


class TestFailuresOfOneArchive:
    def test_a_retry_is_offered_only_for_what_it_can_fix(
        self, review, select_entries, job, monkeypatch
    ) -> None:
        reviewed = review({"empty.stl": b"", "lid.stl": LID, "guide.md": b"# Guide\n"})

        def refuse(*_args, **_kwargs):
            raise OperationError("storage_unavailable")

        monkeypatch.setattr(document_uploads, "publish", refuse)
        accepted = select_entries(
            reviewed["result"]["archive_id"],
            names=["empty.stl", "lid.stl"],
            intake={"mode": "separate", "documents": ["guide.md"]},
        )

        partial = job(accepted.json()["job_id"])

        assert partial["failed_items"] == [
            {"name": "empty.stl", "reason": "empty_file", "retryable": False},
            {"name": "guide.md", "reason": "storage_unavailable", "retryable": True},
        ]
        assert partial["retryable"] is True

    def test_a_piece_that_cannot_be_imported_does_not_hold_back_the_guides(
        self, review, select_entries, job
    ) -> None:
        reviewed = review({"empty.stl": b"", "lid.stl": LID, "guide.md": b"# Guide\n"})

        accepted = select_entries(
            reviewed["result"]["archive_id"],
            **_set(("empty.stl", "Empty"), ("lid.stl", "Lid")),
        )

        partial = job(accepted.json()["job_id"])
        assert [item["name"] for item in partial["result"]["documents"]] == ["guide.md"]
        assert partial["failed_items"] == [
            {"name": "empty.stl", "reason": "empty_file", "retryable": False},
            {
                "name": "Assembly",
                "reason": "archive_set_incomplete",
                "retryable": False,
            },
        ]
        assert "multipart_model_id" not in partial["result"]


class TestSameArchiveAgain:
    def test_a_second_upload_reuses_the_models_already_stored(
        self, db_session, review, select_entries, job
    ) -> None:
        names = ["Left/bracket.stl", "Right/bracket.stl", "lid.stl"]
        first = select_entries(review()["result"]["archive_id"], names=names)
        job(first.json()["job_id"])
        models = {row.id for row in _imported_models(db_session)}
        folders = {row.id for row in db_session.exec(select(Collection)).all()}

        second = select_entries(
            review(filename="Renamed.zip")["result"]["archive_id"], names=names
        )

        done = job(second.json()["job_id"])
        assert done["deduplicated"] == 3
        assert {row.id for row in _imported_models(db_session)} == models
        assert {row.id for row in db_session.exec(select(Collection)).all()} == folders

    def test_a_set_can_be_built_from_models_already_stored(
        self, db_session, review, select_entries, job
    ) -> None:
        names = ["Left/bracket.stl", "Right/bracket.stl", "lid.stl"]
        first = select_entries(review()["result"]["archive_id"], names=names)
        job(first.json()["job_id"])

        second = select_entries(
            review(filename="Renamed.zip")["result"]["archive_id"], **_set(*NAMED_APART)
        )

        done = job(second.json()["job_id"])
        assert done["completion"] == "complete", done
        assert len(db_session.exec(select(MultipartModel)).all()) == 1


class TestPiecesInTheTrash:
    """A ZIP never brings a piece back from the Trash without being asked."""

    @pytest.fixture
    def trashed_lid(self, client, auth_headers, review, select_entries, job) -> int:
        """The Model of the lid, in the Trash after a first import."""
        first = review({"lid.stl": LID})["result"]["archive_id"]
        done = job(select_entries(first, names=["lid.stl"]).json()["job_id"])
        client.delete(f"/api/v1/models/{done['model_id']}", headers=auth_headers)
        return done["model_id"]

    @pytest.fixture
    def trashed_files(self, client, auth_headers):
        def read(archive_id: str, headers=auth_headers):
            return client.get(
                f"/api/v1/ingest/archive/{archive_id}/trashed-files", headers=headers
            )

        return read

    def test_the_review_names_the_pieces_in_the_trash(
        self, review, trashed_lid, trashed_files
    ) -> None:
        archive_id = review()["result"]["archive_id"]

        matches = trashed_files(archive_id).json()["matches"]

        assert [
            (match["entry_name"], match["state"], match["model_id"])
            for match in matches
        ] == [("lid.stl", "model_trashed", trashed_lid)]

    def test_a_piece_with_a_live_copy_is_not_named(
        self, review, trashed_lid, make_model, make_file, trashed_files
    ) -> None:
        del trashed_lid
        make_file(
            make_model("Live copy"),
            file_type=FileType.STL,
            sha256=hashlib.sha256(LID).hexdigest(),
        )

        archive_id = review()["result"]["archive_id"]

        assert trashed_files(archive_id).json()["matches"] == []

    def test_an_unconfirmed_piece_stays_in_the_trash(
        self, db_session, review, select_entries, job, trashed_lid
    ) -> None:
        archive_id = review()["result"]["archive_id"]

        done = job(
            select_entries(archive_id, names=["Left/bracket.stl", "lid.stl"]).json()[
                "job_id"
            ]
        )

        assert done["failed_items"] == [
            {"name": "lid.stl", "reason": "upload_in_trash", "retryable": True}
        ]
        db_session.expire_all()
        assert db_session.get(Model, trashed_lid).deleted_at is not None

    def test_a_confirmed_piece_comes_back_into_the_set(
        self, db_session, review, select_entries, job, trashed_lid
    ) -> None:
        archive_id = review()["result"]["archive_id"]

        done = job(
            select_entries(
                archive_id,
                restore=[{"entry_name": "lid.stl", "model_id": trashed_lid}],
                **_set(*NAMED_APART),
            ).json()["job_id"]
        )

        assert done["failed"] == 0
        assert done["result"]["multipart_model_id"] is not None
        db_session.expire_all()
        assert db_session.get(Model, trashed_lid).deleted_at is None

    def test_a_retry_succeeds_after_restoring_the_piece(
        self, client, auth_headers, review, select_entries, job, trashed_lid
    ) -> None:
        archive_id = review()["result"]["archive_id"]
        failed = job(select_entries(archive_id, names=["lid.stl"]).json()["job_id"])
        client.post(f"/api/v1/models/{trashed_lid}/restore", headers=auth_headers)

        client.post(f"/api/v1/jobs/{failed['job_id']}/retry", headers=auth_headers)

        done = job(failed["job_id"])
        assert (done["state"], done["failed"]) == ("completed", 0)
        assert done["model_id"] == trashed_lid

    def test_restoring_an_entry_nobody_chose_is_refused(
        self, review, select_entries, trashed_lid
    ) -> None:
        archive_id = review()["result"]["archive_id"]

        refused = select_entries(
            archive_id,
            names=["Left/bracket.stl"],
            restore=[{"entry_name": "lid.stl", "model_id": trashed_lid}],
        )

        assert (refused.status_code, refused.json()["detail"]) == (
            400,
            "archive_entry_not_found",
        )

    def test_a_piece_in_another_persons_trash_is_never_mentioned(
        self,
        client,
        make_user,
        make_collection,
        grant_role,
        headers_for,
        trashed_lid,
        trashed_files,
    ) -> None:
        del trashed_lid
        editor = make_user("editor")
        grant_role(editor, make_collection("Mine"), CollectionRole.EDIT)
        headers = headers_for(editor)
        inspected = client.post(
            "/api/v1/ingest/archive/inspect",
            headers=headers,
            files={"file": ("Lid.zip", zip_bytes({"lid.stl": LID}), "application/zip")},
        )
        drain_work()

        answer = trashed_files(inspected.json()["job_id"], headers)

        assert (answer.status_code, answer.json()) == (200, {"matches": []})


class TestDestination:
    def _paths(self, session) -> set[str]:
        return {
            row.path for row in session.exec(select(Collection).where(live(Collection)))
        }

    def test_a_folder_named_like_the_archive_is_not_nested_in_itself(
        self, db_session, review, select_entries, job
    ) -> None:
        archive_id = review(
            {"Bracket/base.stl": LEFT, "Bracket/Extras/lid.stl": LID},
            filename="Bracket.zip",
        )["result"]["archive_id"]

        accepted = select_entries(
            archive_id, names=["Bracket/base.stl", "Bracket/Extras/lid.stl"]
        )

        job(accepted.json()["job_id"])
        assert self._paths(db_session) == {"bracket", "bracket/extras"}

    def test_an_archive_named_like_its_destination_adds_no_level(
        self, db_session, review, select_entries, job, make_collection
    ) -> None:
        make_collection("Bracket")
        archive_id = review({"base.stl": LEFT}, filename="bracket.zip")["result"][
            "archive_id"
        ]

        accepted = select_entries(archive_id, names=["base.stl"], collection="bracket")

        job(accepted.json()["job_id"])
        assert self._paths(db_session) == {"bracket"}

    def test_folders_with_different_names_are_kept(
        self, db_session, review, select_entries, job
    ) -> None:
        accepted = select_entries(
            review()["result"]["archive_id"],
            names=["Left/bracket.stl", "Right/bracket.stl"],
        )

        job(accepted.json()["job_id"])
        assert self._paths(db_session) == {
            "assembly",
            "assembly/left",
            "assembly/right",
        }


class TestArchiveWithoutModels:
    GUIDES = {"guide.md": b"# Assembly\n", "manual.pdf": b"%PDF-1.4\nManual"}

    def test_offers_its_documents(self, review) -> None:
        inspected = review(self.GUIDES)

        assert inspected["state"] == "completed", inspected
        entries = inspected["result"]["entries"]
        assert {row["name"] for row in entries if row["is_document"]} == set(
            self.GUIDES
        )

    def test_imports_the_chosen_documents(
        self, db_session, review, select_entries, job
    ) -> None:
        accepted = select_entries(
            review(self.GUIDES)["result"]["archive_id"],
            names=[],
            intake={"mode": "separate", "documents": ["guide.md", "manual.pdf"]},
        )

        assert accepted.status_code == 202, accepted.text
        done = job(accepted.json()["job_id"])
        assert (done["state"], done["completion"], done["error"]) == (
            "completed",
            "complete",
            None,
        )
        assert len(db_session.exec(select(Document)).all()) == 2
        assert _imported_models(db_session) == []

    def test_says_where_the_documents_went(
        self, db_session, review, select_entries, job
    ) -> None:
        accepted = select_entries(
            review(self.GUIDES, "Manuals.zip")["result"]["archive_id"],
            names=[],
            intake={"mode": "separate", "documents": ["guide.md"]},
        )

        done = job(accepted.json()["job_id"])

        folder = db_session.exec(select(Collection)).one()
        assert done["result"]["documents_home"] == {
            "collection_id": folder.id,
            "path": folder.path,
            "label": "Manuals",
        }

    def test_an_archive_with_nothing_usable_is_refused(self, review) -> None:
        refused = review({"setup.exe": b"MZ"})

        assert refused["state"] == "failed"
        assert refused["error"] == "no_importable_files"

    def test_says_nothing_about_documents_nobody_chose(
        self, review, select_entries, job
    ) -> None:
        accepted = select_entries(
            review()["result"]["archive_id"],
            names=["lid.stl"],
            intake={"mode": "separate", "documents": []},
        )

        assert "documents_home" not in job(accepted.json()["job_id"])["result"]

    def test_a_selection_of_nothing_is_refused(self, review, select_entries) -> None:
        response = select_entries(
            review()["result"]["archive_id"],
            names=[],
            intake={"mode": "separate", "documents": []},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "no_entries_selected"
