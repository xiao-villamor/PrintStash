"""Slicers send G-code to PrintStash as if it were an OctoPrint server.

They show a refusal only in a form their OctoPrint client can read, so the tests
assert the exact status, type and text on the wire. A print that was not queued
must never read as one that was.
"""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import _overlay, settings
from app.db.models import (
    ApiKeyAccess,
    CollectionRole,
    File,
    FileRevisionStatus,
    FileType,
    IngestRequest,
    Job,
    JobState,
    Model,
    PrinterRole,
    PrintJob,
    SlicerPrintRequest,
    SlicerPrintState,
    StagingLease,
    User,
)
from app.db.models.types import SENTINEL_FILE_HASH
from app.db.scopes import live
from tests.integration.api.v1._ingest_assertions import drain_work

LIBRARY = "/slicer"
GCODE = b"; printing object bracket.stl id:0 copy 0\nG28\nG1 X10 Y10 E1\n"
SEVERAL = (
    b"; printing object body.stl id:0 copy 0\nG28\n"
    b"; printing object lid.stl id:1 copy 0\nG1 X10 Y10 E1\n"
)
SOURCELESS = b"G28\nG1 X10 Y10 E1\n"
LIBRARY_KEYS = [ApiKeyAccess.LIBRARY_UPLOAD, ApiKeyAccess.LIBRARY_WRITE]
PRINT_KEYS = [ApiKeyAccess.SLICER_PRINT, ApiKeyAccess.ACCOUNT]
READ_KEYS = [ApiKeyAccess.LIBRARY_READ, ApiKeyAccess.LIBRARY_EDIT]


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    """Every accepted upload is staged on disk."""


@pytest.fixture
def owner(make_user) -> User:
    return make_user("owner", superuser=True)


@pytest.fixture
def owner_key(owner, make_api_key) -> str:
    return make_api_key(owner)[1]


@pytest.fixture
def member(make_user) -> User:
    return make_user("member")


def printer_address(printer) -> str:
    return f"/slicer/printers/{printer.id}"


def upload(
    client: TestClient,
    key: str,
    *,
    address: str = LIBRARY,
    filename: str = "bracket.gcode",
    content: bytes = GCODE,
    **fields: str,
):
    """Send the parts a Slic3r-family slicer sends."""
    return client.post(
        f"{address}/api/files/local",
        headers={"X-Api-Key": key},
        data={"print": "false", "path": "", **fields},
        files={"file": (filename, content, "application/octet-stream")},
    )


def assert_shown(response, status: int, words: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "text/plain"
    assert len(response.text) <= 100
    assert words in response.text


def revisions(session: Session) -> list[File]:
    return list(
        session.exec(
            select(File).where(
                live(File),
                File.file_type == FileType.GCODE,
                File.sha256 != SENTINEL_FILE_HASH,
            )
        ).all()
    )


def only_revision(session: Session) -> File:
    [revision] = revisions(session)
    return revision


def sliced_archive(*names: str) -> bytes:
    objects = "".join(
        f'<object identify_id="{index}" name="{name}" skipped="false"/>'
        for index, name in enumerate(names)
    )
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("Metadata/plate_1.gcode", "G28\n")
        archive.writestr(
            "Metadata/slice_info.config",
            f'<config><plate><metadata key="index" value="1"/>{objects}</plate></config>',
        )
    return stream.getvalue()


class TestAccess:
    @pytest.mark.parametrize(
        "header", ["X-Api-Key", "Authorization"], ids=["octoprint", "bearer"]
    )
    def test_accepts_an_account_key(self, client, owner_key, header) -> None:
        value = owner_key if header == "X-Api-Key" else f"Bearer {owner_key}"

        response = client.get("/slicer/api/version", headers={header: value})

        assert response.status_code == 200, response.text

    @pytest.mark.parametrize("access", [*LIBRARY_KEYS, ApiKeyAccess.SLICER_PRINT])
    def test_accepts_a_key_that_can_upload(
        self, client, owner, make_api_key, access
    ) -> None:
        _, key = make_api_key(owner, access=access)

        response = client.get("/slicer/api/version", headers={"X-Api-Key": key})

        assert response.status_code == 200, response.text

    @pytest.mark.parametrize("access", READ_KEYS)
    def test_refuses_a_key_that_cannot_upload(
        self, client, db_session, owner, make_api_key, access
    ) -> None:
        _, key = make_api_key(owner, access=access)

        response = upload(client, key)

        assert_shown(response, 403, "cannot upload")
        assert db_session.exec(select(IngestRequest)).all() == []

    @pytest.mark.parametrize("state", ["revoked", "expired"])
    def test_refuses_a_key_that_ended(
        self, client, db_session, owner, make_api_key, state
    ) -> None:
        _, key = make_api_key(owner, **{state: True})

        response = upload(client, key)

        assert_shown(response, 401, "does not accept this API key")
        assert db_session.exec(select(IngestRequest)).all() == []

    @pytest.mark.parametrize("access", [*PRINT_KEYS, *LIBRARY_KEYS])
    def test_refuses_the_key_of_an_inactive_user(
        self, client, make_user, make_api_key, access
    ) -> None:
        _, key = make_api_key(make_user(active=False), access=access)

        response = client.get("/slicer/api/version", headers={"X-Api-Key": key})

        assert_shown(response, 401, "does not accept this API key")

    def test_refuses_a_request_without_a_key(self, client) -> None:
        response = client.get("/slicer/api/version")

        assert_shown(response, 401, "does not accept this API key")

    def test_refuses_a_browser_session(self, client, auth_headers) -> None:
        response = client.get("/slicer/api/version", headers=auth_headers)

        assert_shown(response, 401, "does not accept this API key")

    def test_reads_the_octoprint_key_before_the_bearer_key(
        self, client, owner, owner_key, make_api_key
    ) -> None:
        _, revoked = make_api_key(owner, revoked=True)

        response = client.get(
            "/slicer/api/version",
            headers={"X-Api-Key": revoked, "Authorization": f"Bearer {owner_key}"},
        )

        assert response.status_code == 401

    def test_limits_wrong_keys(self, client) -> None:
        attempts = [
            client.get("/slicer/api/version", headers={"X-Api-Key": f"psk_{n}"})
            for n in range(11)
        ]

        assert [attempt.status_code for attempt in attempts] == [401] * 10 + [429]
        assert_shown(attempts[-1], 429, "Wait a minute")

    def test_lets_a_right_key_poll_past_the_limit(self, client, owner_key) -> None:
        polls = [
            client.get("/slicer/api/printer", headers={"X-Api-Key": owner_key})
            for _ in range(15)
        ]

        assert {poll.status_code for poll in polls} == {200}

    def test_notes_when_the_key_was_last_used(
        self, client, db_session, owner, make_api_key
    ) -> None:
        record, key = make_api_key(owner)

        client.get("/slicer/api/version", headers={"X-Api-Key": key})

        db_session.refresh(record)
        assert record.last_used_at is not None

    def test_never_logs_the_key(self, client, owner_key, caplog) -> None:
        caplog.set_level(logging.DEBUG)

        upload(client, owner_key)
        upload(client, "psk_wrong-secret")

        assert owner_key not in caplog.text
        assert "wrong-secret" not in caplog.text


class TestPrinterAddress:
    def test_answers_a_user_who_can_see_the_printer(
        self, client, member, make_api_key, make_printer, grant_printer_role
    ) -> None:
        printer = make_printer()
        grant_printer_role(member, printer, PrinterRole.VIEW)
        _, key = make_api_key(member)

        response = client.get(
            f"{printer_address(printer)}/api/version", headers={"X-Api-Key": key}
        )

        assert response.status_code == 200, response.text

    @pytest.mark.parametrize("exists", [True, False], ids=["hidden", "missing"])
    def test_does_not_tell_a_hidden_printer_from_a_missing_one(
        self, client, member, make_api_key, make_printer, exists
    ) -> None:
        printer_id = make_printer().id if exists else 999_999
        _, key = make_api_key(member)

        response = client.get(
            f"/slicer/printers/{printer_id}/api/version", headers={"X-Api-Key": key}
        )

        assert_shown(response, 404, "does not exist, or you cannot see")

    def test_refuses_a_trashed_printer(self, client, owner_key, make_printer) -> None:
        printer = make_printer(trashed=True)

        response = upload(client, owner_key, address=printer_address(printer))

        assert_shown(response, 404, "does not exist")


class TestAnswersSlicersCheck:
    """Each assertion is a check the slicer's own source makes."""

    def test_version_satisfies_the_slic3r_connection_test(
        self, client, owner_key
    ) -> None:
        body = client.get(
            "/slicer/api/version", headers={"X-Api-Key": owner_key}
        ).json()

        assert body["api"]
        assert body["text"].startswith("OctoPrint")

    def test_version_satisfies_cura(self, client, owner_key) -> None:
        body = client.get(
            "/slicer/api/version", headers={"X-Api-Key": owner_key}
        ).json()

        assert re.fullmatch(r"\d+\.\d+\.\d+", body["server"])

    def test_settings_offer_no_sd_card_to_cura(self, client, owner_key) -> None:
        body = client.get(
            "/slicer/api/settings", headers={"X-Api-Key": owner_key}
        ).json()

        assert body["feature"]["sdSupport"] is False

    def test_printer_reads_as_idle_to_cura(self, client, owner_key) -> None:
        flags = client.get(
            "/slicer/api/printer", headers={"X-Api-Key": owner_key}
        ).json()["state"]["flags"]

        read_by_cura = {
            "error",
            "closedOrError",
            "paused",
            "pausing",
            "printing",
            "cancelling",
            "ready",
            "operational",
        }
        assert {name for name in read_by_cura if flags[name]} == {
            "ready",
            "operational",
        }

    def test_job_reads_as_idle_to_cura(self, client, owner_key) -> None:
        body = client.get("/slicer/api/job", headers={"X-Api-Key": owner_key}).json()

        assert body["state"] == "Operational"
        assert body["progress"] == {
            "completion": None,
            "printTime": None,
            "printTimeLeft": None,
        }
        assert body["job"]["file"]["name"] is None

    def test_upload_names_the_file_in_the_location_cura_splits(
        self, client, owner_key
    ) -> None:
        response = upload(client, owner_key, filename="My bracket.gcode")

        assert response.status_code == 201, response.text
        assert response.headers["location"].split("api/")[1] == (
            "files/local/My%20bracket.gcode"
        )

    def test_upload_does_not_claim_a_started_print(
        self, client, owner_key, make_printer
    ) -> None:
        response = upload(
            client, owner_key, address=printer_address(make_printer()), print="true"
        )

        assert response.json()["effectivePrint"] is False


class TestFiling:
    def test_files_the_gcode_on_its_source_model(
        self, client, db_session, owner_key, make_model, make_file
    ) -> None:
        model = make_model("Bracket")
        make_file(model, file_type=FileType.STL, filename="bracket.stl")

        response = upload(client, owner_key)

        assert response.status_code == 201, response.text
        drain_work()
        revision = only_revision(db_session)
        assert (revision.model_id, revision.revision_status) == (
            model.id,
            FileRevisionStatus.NEEDS_TEST,
        )

    def test_files_a_sliced_archive_on_its_source_model(
        self, client, db_session, owner_key, make_model, make_file
    ) -> None:
        model = make_model("Bracket")
        make_file(model, file_type=FileType.STL, filename="bracket.stl")

        upload(
            client,
            owner_key,
            filename="bracket.gcode.3mf",
            content=sliced_archive("bracket.stl"),
            plateindex="1",
        )

        drain_work()
        assert only_revision(db_session).model_id == model.id

    @pytest.mark.parametrize("suffix", [".gcode", ".gco", ".bgcode", ".gcode.3mf"])
    def test_keeps_a_file_without_a_known_source_as_its_own_model(
        self, client, db_session, owner_key, suffix
    ) -> None:
        response = upload(
            client, owner_key, filename=f"calibration{suffix}", content=SOURCELESS
        )

        assert response.status_code == 201, response.text
        drain_work()
        model = db_session.get(Model, only_revision(db_session).model_id)
        assert model is not None
        assert model.name == "calibration"

    def test_reads_the_folder_as_a_collection(
        self, client, db_session, owner_key, make_collection
    ) -> None:
        collection = make_collection("Parts")

        upload(client, owner_key, content=SOURCELESS, path="Parts/")

        drain_work()
        model = db_session.get(Model, only_revision(db_session).model_id)
        assert model is not None
        assert model.collection_id == collection.id

    def test_keeps_ambiguous_gcode_apart_from_its_candidates(
        self, client, db_session, owner_key, make_model, make_file
    ) -> None:
        candidates = [make_model("Left"), make_model("Right")]
        for model in candidates:
            make_file(model, file_type=FileType.STL, filename="bracket.stl")

        response = upload(client, owner_key)

        assert response.status_code == 201, response.text
        drain_work()
        assert only_revision(db_session).model_id not in {
            model.id for model in candidates
        }

    def test_says_why_ambiguous_gcode_is_apart(
        self, client, db_session, owner, owner_key, headers_for, make_model, make_file
    ) -> None:
        for name in ("Left", "Right"):
            make_file(make_model(name), file_type=FileType.STL, filename="bracket.stl")
        upload(client, owner_key)
        drain_work()
        revision = only_revision(db_session)

        body = client.get(
            f"/api/v1/models/{revision.model_id}",
            headers=headers_for(owner),
        ).json()

        context = body["files"][0]["metadata"]["native_context"]
        assert context["source_match"] == "ambiguous"

    def test_files_ambiguous_gcode_where_a_member_can_edit(
        self,
        client,
        db_session,
        member,
        make_api_key,
        make_collection,
        make_model,
        make_file,
        grant_role,
    ) -> None:
        collection = make_collection("Shared")
        grant_role(member, collection, CollectionRole.EDIT)
        for name in ("Left", "Right"):
            make_file(
                make_model(name, collection=collection),
                file_type=FileType.STL,
                filename="bracket.stl",
            )
        _, key = make_api_key(member)

        response = upload(client, key)

        assert response.status_code == 201, response.text
        drain_work()
        model = db_session.get(Model, only_revision(db_session).model_id)
        assert model is not None
        assert model.collection_id == collection.id

    def test_does_not_attach_to_a_model_the_user_cannot_edit(
        self,
        client,
        db_session,
        member,
        make_api_key,
        make_collection,
        make_model,
        make_file,
        grant_role,
    ) -> None:
        shown = make_collection("Shown")
        own = make_collection("Own")
        grant_role(member, shown, CollectionRole.VIEW)
        grant_role(member, own, CollectionRole.EDIT)
        source = make_model("Bracket", collection=shown)
        make_file(source, file_type=FileType.STL, filename="bracket.stl")
        _, key = make_api_key(member)

        upload(client, key, path="Own")

        drain_work()
        assert only_revision(db_session).model_id != source.id

    def test_asks_a_member_for_a_collection(
        self, client, db_session, member, make_api_key
    ) -> None:
        _, key = make_api_key(member)

        response = upload(client, key)

        assert_shown(response, 422, "Type a Collection before the name")
        assert db_session.exec(select(IngestRequest)).all() == []
        assert list(settings.incoming_dir.glob("*")) == []

    def test_refuses_a_collection_a_member_can_only_view(
        self, client, member, make_api_key, make_collection, grant_role
    ) -> None:
        grant_role(member, make_collection("Shown"), CollectionRole.VIEW)
        _, key = make_api_key(member)

        response = upload(client, key, path="Shown")

        assert_shown(response, 422, "You cannot add files to this Collection")

    def test_sending_the_same_file_twice_keeps_one_revision(
        self, client, db_session, owner_key
    ) -> None:
        for _ in range(2):
            assert upload(client, owner_key).status_code == 201
            drain_work()

        assert len(revisions(db_session)) == 1

    def test_sending_a_trashed_file_again_brings_it_back(
        self, client, db_session, owner_key, owner, make_model, make_file
    ) -> None:
        from app.core.time import utcnow

        make_file(make_model("Bracket"), file_type=FileType.STL, filename="bracket.stl")
        upload(client, owner_key)
        drain_work()
        trashed = only_revision(db_session)
        trashed.deleted_at = utcnow()
        db_session.add(trashed)
        db_session.commit()

        upload(client, owner_key)

        drain_work()
        assert only_revision(db_session).id != trashed.id

    def test_a_file_whose_model_is_in_the_trash_arrives_as_another_model(
        self, client, db_session, owner_key
    ) -> None:
        from app.core.time import utcnow

        upload(client, owner_key, content=SOURCELESS)
        drain_work()
        discarded = db_session.get_one(Model, only_revision(db_session).model_id)
        discarded.deleted_at = utcnow()
        db_session.add(discarded)
        db_session.commit()

        upload(client, owner_key, content=SOURCELESS)
        drain_work()

        db_session.refresh(discarded)
        assert discarded.deleted_at is not None
        live_models = {row.model_id for row in revisions(db_session)}
        assert len(live_models - {discarded.id}) == 1


class TestKnownSources:
    """The plugin says which library files lie on the plate."""

    @pytest.fixture
    def twins(self, make_model, make_file) -> list[File]:
        return [
            make_file(make_model(name), file_type=FileType.STL, filename="bracket.stl")
            for name in ("Left", "Right")
        ]

    @staticmethod
    def named(*sources: tuple[str, File]) -> str:
        return json.dumps(
            [{"name": name, "file_id": file.id} for name, file in sources]
        )

    def test_decides_between_models_with_the_same_file_name(
        self, client, db_session, owner_key, twins
    ) -> None:
        response = upload(
            client, owner_key, sources=self.named(("bracket.stl", twins[1]))
        )

        assert response.status_code == 201, response.text
        drain_work()
        revision = only_revision(db_session)
        assert (revision.model_id, revision.design_version_id) == (
            twins[1].model_id,
            twins[1].design_version_id,
        )

    def test_returns_to_the_model_of_the_project_it_was_opened_from(
        self, client, db_session, owner_key, twins, make_file
    ) -> None:
        project_of = make_file(
            db_session.get(Model, twins[1].model_id), file_type=FileType.GCODE
        )

        response = upload(
            client, owner_key, sources=self.named(("bracket.stl", project_of))
        )

        assert response.status_code == 201, response.text
        drain_work()
        db_session.expire_all()
        assert {file.model_id for file in revisions(db_session)} == {twins[1].model_id}

    def test_files_a_plate_of_several_parts_on_their_model(
        self, client, db_session, owner_key, make_model, make_file
    ) -> None:
        model = make_model("Box")
        body, lid = (
            make_file(model, file_type=FileType.STL, filename=name)
            for name in ("body.stl", "lid.stl")
        )

        upload(
            client,
            owner_key,
            content=SEVERAL,
            sources=self.named(("body.stl", body), ("lid.stl", lid)),
        )

        drain_work()
        assert only_revision(db_session).model_id == model.id

    @pytest.mark.parametrize("known", [1, 2], ids=["a-stranger", "two-models"])
    def test_keeps_a_mixed_plate_on_its_own(
        self, client, db_session, owner_key, make_model, make_file, known
    ) -> None:
        parts = [
            (name, make_file(make_model(name), file_type=FileType.STL, filename=name))
            for name in ("body.stl", "lid.stl")
        ]

        upload(client, owner_key, content=SEVERAL, sources=self.named(*parts[:known]))

        drain_work()
        assert only_revision(db_session).model_id not in {
            file.model_id for _, file in parts
        }

    def test_ignores_a_source_that_is_gone(
        self, client, db_session, owner_key, make_model, make_file
    ) -> None:
        trashed, live_source = (
            make_file(
                make_model(name),
                file_type=FileType.STL,
                filename="bracket.stl",
                trashed=trashed,
            )
            for name, trashed in (("Old", True), ("New", False))
        )

        upload(client, owner_key, sources=self.named(("bracket.stl", trashed)))

        drain_work()
        assert only_revision(db_session).model_id == live_source.model_id

    def test_does_not_add_to_a_model_the_user_only_sees(
        self,
        client,
        db_session,
        member,
        make_api_key,
        make_collection,
        make_model,
        make_file,
        grant_role,
    ) -> None:
        seen, own = make_collection("Seen"), make_collection("Own")
        grant_role(member, seen, CollectionRole.VIEW)
        grant_role(member, own, CollectionRole.EDIT)
        source = make_file(
            make_model(collection=seen), file_type=FileType.STL, filename="bracket.stl"
        )
        _, key = make_api_key(member)

        response = upload(
            client, key, path="Own", sources=self.named(("bracket.stl", source))
        )

        assert response.status_code == 201, response.text
        drain_work()
        assert only_revision(db_session).model_id != source.model_id

    @pytest.mark.parametrize("sources", ["{", "[1]", '[{"name": "a", "file_id": 0}]'])
    def test_refuses_a_list_it_cannot_read(self, client, owner_key, sources) -> None:
        response = upload(client, owner_key, sources=sources)

        assert_shown(response, 400, "source files is not valid")


class TestRevisionNote:
    @pytest.mark.parametrize("known", [True, False], ids=["attached", "own-model"])
    def test_keeps_what_was_written_at_the_slicer(
        self, client, db_session, owner_key, make_model, make_file, known
    ) -> None:
        if known:
            make_file(make_model(), file_type=FileType.STL, filename="bracket.stl")

        upload(client, owner_key, revision_label=" Strong ", revision_notes="Brim 5 mm")

        drain_work()
        revision = only_revision(db_session)
        assert (revision.revision_label, revision.revision_notes) == (
            "Strong",
            "Brim 5 mm",
        )

    @pytest.mark.parametrize(
        "note",
        [{"revision_label": "x" * 129}, {"revision_notes": "x" * 4097}],
        ids=["label", "notes"],
    )
    def test_refuses_a_note_that_does_not_fit(self, client, owner_key, note) -> None:
        assert_shown(upload(client, owner_key, **note), 400, "too long")


class TestRefusedFiles:
    @pytest.mark.parametrize(
        "filename", ["model.stl", "notes.txt", "project.3mf", "noextension"]
    )
    def test_refuses_what_is_not_gcode(
        self, client, db_session, owner_key, filename
    ) -> None:
        response = upload(client, owner_key, filename=filename)

        assert_shown(response, 415, ".gcode.3mf")
        assert db_session.exec(select(IngestRequest)).all() == []

    def test_refuses_a_form_without_a_file(self, client, owner_key) -> None:
        response = client.post(
            "/slicer/api/files/local",
            headers={"X-Api-Key": owner_key},
            files={"print": (None, "false")},
        )

        assert_shown(response, 400, "No file arrived")

    @pytest.mark.parametrize("path", ["../secrets", "Parts/..", "x" * 1025])
    def test_refuses_an_unusable_folder(self, client, owner_key, path) -> None:
        response = upload(client, owner_key, path=path)

        assert_shown(response, 400, "folder name cannot be used")

    @pytest.mark.parametrize("plate", ["0", "-1", "one", "99999999999999"])
    def test_refuses_an_impossible_plate(self, client, owner_key, plate) -> None:
        response = upload(
            client,
            owner_key,
            filename="plate.gcode.3mf",
            content=sliced_archive("bracket.stl"),
            plateindex=plate,
        )

        assert_shown(response, 400, "plate number")

    def test_drops_the_folder_a_file_name_carries(
        self, client, db_session, owner_key
    ) -> None:
        upload(client, owner_key, filename="..\\..\\etc\\part.gcode")

        request = db_session.exec(select(IngestRequest)).one()
        assert request.original_filename == "part.gcode"

    def test_refuses_a_file_over_the_limit(self, client, owner_key) -> None:
        _overlay["max_upload_mb"] = 0.001

        response = upload(client, owner_key, content=SOURCELESS * 200)

        assert_shown(response, 413, "larger than PrintStash allows")

    def test_an_unreadable_archive_is_still_kept(
        self, client, db_session, owner_key
    ) -> None:
        response = upload(
            client, owner_key, filename="broken.gcode.3mf", content=b"not a zip"
        )

        assert response.status_code == 201, response.text
        assert db_session.exec(select(StagingLease)).one() is not None


class TestUploadAndPrint:
    """A print is only ever queued, and a refusal never looks like success."""

    @pytest.fixture
    def printing_member(
        self, member, make_collection, grant_role, make_printer, grant_printer_role
    ):
        grant_role(member, make_collection("Parts"), CollectionRole.EDIT)
        printer = make_printer()
        grant_printer_role(member, printer, PrinterRole.PRINT)
        return member, printer

    def _queued(self, session: Session) -> list[PrintJob]:
        return list(session.exec(select(PrintJob)).all())

    @pytest.mark.parametrize("value", ["true", "True", "yes", "1"])
    def test_records_the_print_with_the_upload(
        self, client, db_session, printing_member, make_api_key, value
    ) -> None:
        member, printer = printing_member
        _, key = make_api_key(member)

        response = upload(
            client, key, address=printer_address(printer), path="Parts", print=value
        )

        assert response.status_code == 201, response.text
        wanted = db_session.exec(select(SlicerPrintRequest)).one()
        assert (wanted.printer_id, wanted.state, wanted.upload_job_id) == (
            printer.id,
            SlicerPrintState.WAITING,
            response.json()["printstash"]["job_id"],
        )

    def test_upload_alone_asks_for_no_print(
        self, client, db_session, owner_key, make_printer
    ) -> None:
        upload(client, owner_key, address=printer_address(make_printer()))

        drain_work()
        assert db_session.exec(select(SlicerPrintRequest)).all() == []
        assert self._queued(db_session) == []

    @pytest.mark.parametrize("access", PRINT_KEYS)
    def test_a_key_that_can_print_records_the_print(
        self, client, db_session, printing_member, make_api_key, access
    ) -> None:
        member, printer = printing_member
        _, key = make_api_key(member, access=access)

        response = upload(
            client, key, address=printer_address(printer), path="Parts", print="true"
        )

        assert response.status_code == 201, response.text
        wanted = db_session.exec(select(SlicerPrintRequest)).one()
        assert wanted.printer_id == printer.id

    @pytest.mark.parametrize("access", LIBRARY_KEYS)
    def test_a_library_key_cannot_print(
        self, client, db_session, owner, make_api_key, make_printer, access
    ) -> None:
        _, key = make_api_key(owner, access=access)

        response = upload(
            client, key, address=printer_address(make_printer()), print="true"
        )

        assert_shown(response, 422, "NOT queued. Printing needs a key")
        drain_work()
        assert only_revision(db_session) is not None
        assert self._queued(db_session) == []

    def test_a_user_without_the_print_role_cannot_print(
        self,
        client,
        db_session,
        member,
        make_api_key,
        make_collection,
        grant_role,
        make_printer,
        grant_printer_role,
    ) -> None:
        grant_role(member, make_collection("Parts"), CollectionRole.EDIT)
        printer = make_printer()
        grant_printer_role(member, printer, PrinterRole.VIEW)
        _, key = make_api_key(member)

        response = upload(
            client, key, address=printer_address(printer), path="Parts", print="true"
        )

        assert_shown(response, 422, "NOT queued. You cannot print")
        drain_work()
        assert only_revision(db_session) is not None
        assert self._queued(db_session) == []

    def test_the_library_address_cannot_print(
        self, client, db_session, owner_key
    ) -> None:
        response = upload(client, owner_key, print="true")

        assert_shown(response, 422, "NOT queued. To print, use the address")
        drain_work()
        assert only_revision(db_session) is not None
        assert self._queued(db_session) == []

    def test_a_refused_upload_records_no_print(
        self, client, db_session, printing_member, make_api_key
    ) -> None:
        member, printer = printing_member
        _, key = make_api_key(member)

        response = upload(client, key, address=printer_address(printer), print="true")

        assert response.status_code == 422
        assert db_session.exec(select(SlicerPrintRequest)).all() == []
        assert (
            db_session.exec(select(Job).where(Job.state == JobState.QUEUED)).all() == []
        )
