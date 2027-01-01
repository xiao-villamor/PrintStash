"""The project a Revision was sliced from is kept once and opens again as it was."""

import io
import zipfile

import pytest
from sqlmodel import Session, select

from app.db.models import (
    ApiKeyAccess,
    CollectionRole,
    File,
    FileType,
    OwnedStorageObject,
    RevisionProject,
    StorageObjectState,
)
from app.modules.library import revision_projects
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_stored_revision_project, project_bytes
from tests.factories.revision_projects import build_revision_project


def _url(revision) -> str:
    return f"/api/v1/files/{revision.id}/project"


def _send(client, revision, headers, content: bytes = b""):
    return client.put(
        _url(revision),
        headers=headers,
        files={"file": ("plate.3mf", content or project_bytes(), "model/3mf")},
    )


def _package_without_a_model() -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", "<Relationships/>")
    return stream.getvalue()


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    """Every accepted project is staged and stored on disk."""


@pytest.fixture
def revision(make_model, make_file):
    return make_file(make_model(), file_type=FileType.GCODE, filename="lid.gcode.3mf")


@pytest.fixture
def shared(make_collection, make_model, make_file):
    """A Revision in a Collection, for people who are not administrators."""
    folder = make_collection("Shared")
    model = make_model(collection=folder)
    return folder, make_file(model, file_type=FileType.GCODE, filename="lid.gcode")


@pytest.fixture
def plugin_key(make_user, make_api_key) -> dict[str, str]:
    owner = make_user("owner", superuser=True)
    _, key = make_api_key(owner, access=ApiKeyAccess.LIBRARY_UPLOAD)
    return {"Authorization": f"Bearer {key}"}


class TestKeepProject:
    def test_gives_back_the_same_bytes(self, client, revision, plugin_key) -> None:
        kept = _send(client, revision, plugin_key, project_bytes("supports"))

        assert kept.status_code == 200, kept.text
        opened = client.get(_url(revision), headers=plugin_key)
        assert opened.content == project_bytes("supports")
        assert 'filename="lid.3mf"' in opened.headers["content-disposition"]

    def test_records_the_proof_a_deletion_needs(
        self, client, db_session, revision, plugin_key
    ) -> None:
        _send(client, revision, plugin_key)

        project = db_session.exec(select(RevisionProject)).one()
        owned = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "revision_project"
            )
        ).one()
        assert owned.key == get_backend().revision_project_key(
            revision.id, project.filename
        )
        assert owned.state is StorageObjectState.COMMITTED
        assert owned.sha256 == project.sha256

    def test_keeps_the_first_project(self, client, revision, plugin_key) -> None:
        first = _send(client, revision, plugin_key, project_bytes("first"))

        again = _send(client, revision, plugin_key, project_bytes("second"))

        assert again.json() == first.json()
        opened = client.get(_url(revision), headers=plugin_key)
        assert opened.content == project_bytes("first")

    def test_is_named_in_the_model(self, client, revision, plugin_key) -> None:
        kept = _send(client, revision, plugin_key).json()

        body = client.get(
            f"/api/v1/models/{revision.model_id}", headers=plugin_key
        ).json()

        assert body["files"][0]["project"] == kept

    @pytest.mark.parametrize(
        "content",
        [b"G28\n", project_bytes()[:-40], _package_without_a_model()],
        ids=["gcode", "cut-short", "no-model"],
    )
    def test_refuses_what_is_not_a_project(
        self, client, db_session, revision, plugin_key, content
    ) -> None:
        response = _send(client, revision, plugin_key, content)

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "revision_project_invalid"
        assert db_session.exec(select(RevisionProject)).all() == []

    @pytest.fixture
    def meanwhile(self, monkeypatch):
        """Run something in the database just before the project is recorded."""

        def arrange(change) -> None:
            prepare = revision_projects.prepare_file

            def prepared(session: Session, *args, **options):
                candidate = prepare(session, *args, **options)
                change(session)
                session.commit()
                return candidate

            monkeypatch.setattr(revision_projects, "prepare_file", prepared)

        return arrange

    @staticmethod
    def _committed(session: Session) -> list[OwnedStorageObject]:
        return [
            owned
            for owned in session.exec(
                select(OwnedStorageObject).where(
                    OwnedStorageObject.object_kind == "revision_project"
                )
            )
            if owned.state is StorageObjectState.COMMITTED
        ]

    def test_two_uploads_at_once_keep_one_project(
        self, client, db_session, revision, plugin_key, meanwhile
    ) -> None:
        meanwhile(
            lambda session: build_revision_project(session, revision, size_bytes=77)
        )

        response = _send(client, revision, plugin_key)

        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert db_session.exec(select(RevisionProject)).one().size_bytes == 77
        assert self._committed(db_session) == []

    def test_a_revision_deleted_meanwhile_is_not_found(
        self, client, db_session, revision, plugin_key, meanwhile
    ) -> None:
        meanwhile(lambda session: session.delete(session.get_one(File, revision.id)))

        response = _send(client, revision, plugin_key)

        assert (response.status_code, response.json()["detail"]) == (
            404,
            "file_not_found",
        )
        assert self._committed(db_session) == []

    def test_a_failure_while_recording_leaves_nothing(
        self, client, db_session, revision, plugin_key, monkeypatch
    ) -> None:
        def broken(*_arguments) -> None:
            raise RuntimeError("disk")

        monkeypatch.setattr(revision_projects, "content_changed", broken)

        with pytest.raises(RuntimeError, match="disk"):
            _send(client, revision, plugin_key)

        db_session.expire_all()
        assert db_session.exec(select(RevisionProject)).all() == []
        assert self._committed(db_session) == []

    def test_refuses_a_project_for_a_source_file(
        self, client, make_model, make_file, plugin_key
    ) -> None:
        source = make_file(make_model(), file_type=FileType.STL)

        response = _send(client, source, plugin_key)

        assert response.json()["detail"] == "revision_project_needs_gcode"

    def test_refuses_a_key_that_only_reads(
        self, client, make_user, make_api_key, revision
    ) -> None:
        _, key = make_api_key(
            make_user(superuser=True), access=ApiKeyAccess.LIBRARY_READ
        )

        response = _send(client, revision, {"Authorization": f"Bearer {key}"})

        assert response.status_code == 403

    def test_refuses_someone_who_only_sees_the_model(
        self, client, make_user, grant_role, headers_for, shared
    ) -> None:
        folder, revision = shared
        viewer = make_user("viewer")
        grant_role(viewer, folder, CollectionRole.VIEW)

        assert _send(client, revision, headers_for(viewer)).status_code == 403


class TestDownloadProject:
    def test_opens_for_someone_who_only_sees_the_model(
        self, client, db_session, make_user, grant_role, headers_for, shared
    ) -> None:
        folder, revision = shared
        viewer = make_user("viewer")
        grant_role(viewer, folder, CollectionRole.VIEW)
        build_stored_revision_project(db_session, get_backend(), revision)

        response = client.get(_url(revision), headers=headers_for(viewer))

        assert response.content == project_bytes()

    def test_is_hidden_from_everyone_else(
        self, client, db_session, make_user, headers_for, shared
    ) -> None:
        _, revision = shared
        build_stored_revision_project(db_session, get_backend(), revision)

        response = client.get(_url(revision), headers=headers_for(make_user("other")))

        assert response.status_code in {403, 404}

    @pytest.mark.parametrize(
        ("kept", "status"), [(False, 404), (True, 410)], ids=["never", "lost"]
    )
    def test_says_when_there_is_none(
        self, client, revision, plugin_key, make_revision_project, kept, status
    ) -> None:
        if kept:
            make_revision_project(revision)

        assert client.get(_url(revision), headers=plugin_key).status_code == status

    def test_goes_with_a_trashed_revision(
        self, client, make_model, make_file, make_revision_project, plugin_key
    ) -> None:
        trashed = make_file(make_model(), file_type=FileType.GCODE, trashed=True)
        make_revision_project(trashed)

        assert client.get(_url(trashed), headers=plugin_key).status_code == 404
