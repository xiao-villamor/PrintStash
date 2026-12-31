"""What a purge has to clean up *before* the row it is deleting disappears.

A purge is irreversible and it is not one statement: rows in other tables point
at the thing being deleted, and each pointer has to be dealt with by hand or the
purge fails at commit time — or, worse, succeeds and leaves a pointer to an id
that no longer exists. Two of those pointers are user-visible. A model's
thumbnail points at one artifact; purge that artifact and the model must stop
claiming to have a thumbnail, or every list view asks for bytes that are gone.
And exactly one G-code revision per model is the recommended one; purge that
revision and the recommendation has to move, because a model with G-code and no
recommendation sends the next print to the wrong revision.

The `id is None` guards are the other half of this file. `hard_delete_*` is
called from a GC loop and from the API, and a row that was never persisted has
no dependents, no blobs and no claim to take — returning quietly is right, while
falling through would issue a `DELETE ... WHERE id IS NULL`.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Document,
    DocumentKind,
    File,
    FilePlate,
    FileType,
    InboxItem,
    InboxItemState,
    InboxSourceKind,
    Model,
    MultipartModelChoice,
    MultipartPart,
    PartGroup,
    PartOption,
    PrinterDispatchLease,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    PrintPhoto,
    PrintRequestJob,
    PrintRequestState,
    RevisionProject,
)
from app.modules.derivatives import producers
from app.modules.library import multipart_models, part_options, trash
from app.modules.printing import dispatch_leases, print_spools
from app.modules.storage.storage_deletion import process_storage_delete_intents
from app.schemas.models import PartGroupWrite, PartOptionWrite
from app.schemas.multipart_models import MultipartPartWrite
from tests.factories import (
    build_collection,
    build_collection_share_link,
    build_model,
    build_multipart_model,
    build_print_job,
    build_print_request,
    build_print_request_job,
    build_printer,
    build_stored_file,
    build_stored_print_photo,
    build_stored_revision_project,
    build_user,
    detached_collection,
    detached_file,
    detached_model,
)
from tests.fixtures.three_mf_projects import build_multi_plate_project


class TestHardDeleteFile:
    def test_rechecks_a_recommendation_promoted_before_purge(self, db_session, storage):
        from app.api.v1.admin import admin_delete_resource
        from app.db.models import User

        actor = build_user(db_session, superuser=True)
        model = build_model(db_session)
        original = build_stored_file(
            db_session,
            storage,
            model,
            filename="first.gcode",
            file_type=FileType.GCODE,
            recommended=True,
        )
        survivor = build_stored_file(
            db_session,
            storage,
            model,
            filename="second.gcode",
            file_type=FileType.GCODE,
        )
        latest = build_stored_file(
            db_session,
            storage,
            model,
            filename="latest.gcode",
            file_type=FileType.GCODE,
        )
        survivor_id, latest_id = survivor.id, latest.id
        assert latest.is_recommended is False
        with Session(db_session.get_bind()) as other:
            removed = admin_delete_resource(
                "files",
                original.id,
                hard=False,
                confirm_storage_risk=False,
                current_user=other.get(User, actor.id),
                session=other,
            )
            assert removed.status_code == 204
            assert other.get(File, latest_id).is_recommended is True

        trash.hard_delete_file(db_session, latest)
        db_session.commit()

        with Session(db_session.get_bind()) as fresh:
            assert fresh.get(File, latest_id) is None
            assert fresh.get(File, survivor_id).is_recommended is True

    def test_removes_the_spools_recorded_for_its_attempts(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "planned")
        artifact = build_stored_file(
            db_session, storage, model, filename="planned.gcode"
        )
        job = build_print_job(db_session, artifact)
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(12, "PLA Red", 4),
        )
        db_session.commit()

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        # The attempt goes with its revision, and its plan with the attempt.
        assert db_session.exec(select(PrintJobSpool)).all() == []

    def test_removes_the_photos_of_its_prints(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "photographed")
        doomed, kept = (
            build_stored_file(db_session, storage, model, filename=f"{name}.gcode")
            for name in ("doomed", "kept")
        )
        photos = [
            build_stored_print_photo(
                db_session, storage, build_print_job(db_session, artifact)
            )
            for artifact in (doomed, kept)
        ]
        gone, stays = (
            storage.print_photo_key(photo.job_id, photo.filename) for photo in photos
        )
        kept_id = photos[1].id

        trash.hard_delete_file(db_session, doomed)
        db_session.commit()
        process_storage_delete_intents()

        assert db_session.exec(select(PrintPhoto.id)).all() == [kept_id]
        assert not storage.exists(gone)
        assert storage.exists(stays)

    def test_removes_only_its_own_project(self, db_session: Session, storage) -> None:
        model = build_model(db_session, "projects")
        doomed, kept = (
            build_stored_file(db_session, storage, model, filename=f"{name}.gcode")
            for name in ("doomed", "kept")
        )
        gone, stays = (
            storage.revision_project_key(project.file_id, project.filename)
            for project in (
                build_stored_revision_project(db_session, storage, revision)
                for revision in (doomed, kept)
            )
        )
        kept_id = kept.id

        trash.hard_delete_file(db_session, doomed)
        db_session.commit()
        process_storage_delete_intents()

        assert db_session.exec(select(RevisionProject.file_id)).all() == [kept_id]
        assert not storage.exists(gone)
        assert storage.exists(stays)

    def test_frees_the_printer_its_print_reserved(
        self, db_session: Session, storage
    ) -> None:
        printer = build_printer(db_session)
        artifact = build_stored_file(
            db_session, storage, build_model(db_session, "held"), filename="held.gcode"
        )
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.PRINTING
        )
        assert dispatch_leases.acquire(db_session, printer.id, job.id)
        db_session.commit()

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    def test_refuses_while_a_send_holds_the_printer(
        self, db_session: Session, storage
    ) -> None:
        printer = build_printer(db_session)
        artifact = build_stored_file(
            db_session, storage, build_model(db_session, "sent"), filename="sent.gcode"
        )
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.UPLOADING
        )
        assert dispatch_leases.acquire(db_session, printer.id, job.id)
        db_session.commit()

        with pytest.raises(trash.PurgeConflictError, match="storage_cleanup_blocked"):
            trash.hard_delete_file(db_session, artifact)
        db_session.rollback()

        assert db_session.get_one(PrinterDispatchLease, printer.id).job_id == job.id

    def test_clears_the_thumbnail_pointer_of_the_model_it_illustrated(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "illustrated")
        artifact = build_stored_file(
            db_session, storage, model, filename="illustrated.stl"
        )
        model.thumbnail_file_id = artifact.id
        model.thumbnail_path = "thumbs/illustrated.png"
        db_session.add(model)
        db_session.commit()

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        db_session.refresh(model)
        # Otherwise every list view asks for bytes the purge just removed.
        assert (model.thumbnail_file_id, model.thumbnail_path) == (None, None)

    def test_leaves_another_models_thumbnail_pointer_alone(
        self, db_session: Session, storage
    ) -> None:
        subject = build_model(db_session, "subject")
        bystander = build_model(db_session, "bystander")
        artifact = build_stored_file(
            db_session, storage, subject, filename="subject.stl"
        )
        keeper = build_stored_file(
            db_session, storage, bystander, filename="bystander.stl"
        )
        bystander.thumbnail_file_id = keeper.id
        db_session.add(bystander)
        db_session.commit()

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        db_session.refresh(bystander)
        assert bystander.thumbnail_file_id == keeper.id

    def test_moves_the_recommendation_to_the_newest_surviving_revision(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "revised")
        build_stored_file(
            db_session, storage, model, filename="v1.gcode", file_type=FileType.GCODE
        )
        second = build_stored_file(
            db_session, storage, model, filename="v2.gcode", file_type=FileType.GCODE
        )
        recommended = build_stored_file(
            db_session,
            storage,
            model,
            filename="v3.gcode",
            file_type=FileType.GCODE,
            recommended=True,
        )

        trash.hard_delete_file(db_session, recommended)
        db_session.commit()

        db_session.refresh(second)
        # Newest, not oldest: a model with G-code and no recommendation sends
        # the next print to whichever revision the UI happens to list first.
        assert second.is_recommended is True

    def test_leaves_nothing_recommended_when_no_revision_survives(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "only-revision")
        recommended = build_stored_file(
            db_session,
            storage,
            model,
            filename="only.gcode",
            file_type=FileType.GCODE,
            recommended=True,
        )
        mesh = build_stored_file(db_session, storage, model, filename="only.stl")

        trash.hard_delete_file(db_session, recommended)
        db_session.commit()

        db_session.refresh(mesh)
        # A mesh is not a print target; it must never inherit the recommendation.
        assert mesh.is_recommended is False

    def test_leaves_a_trashed_revision_out_of_the_running(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "trashed-candidate")
        trashed_revision = build_stored_file(
            db_session, storage, model, filename="old.gcode", file_type=FileType.GCODE
        )
        trashed_revision.deleted_at = utcnow()
        db_session.add(trashed_revision)
        db_session.commit()
        recommended = build_stored_file(
            db_session,
            storage,
            model,
            filename="new.gcode",
            file_type=FileType.GCODE,
            recommended=True,
        )

        trash.hard_delete_file(db_session, recommended)
        db_session.commit()

        db_session.refresh(trashed_revision)
        # Promoting a trashed revision would make it recommended *and* invisible.
        assert trashed_revision.is_recommended is False

    def test_removes_the_plates_derived_from_the_artifact(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "plated")
        artifact = build_stored_file(
            db_session,
            storage,
            model,
            filename="plated.3mf",
            file_type=FileType.THREE_MF,
            data=build_multi_plate_project(),
        )
        producers.derive_plates(artifact.id)
        assert db_session.exec(select(FilePlate)).all() != []

        trash.hard_delete_file(db_session, artifact)
        db_session.commit()

        assert db_session.exec(select(FilePlate)).all() == []

    def test_does_nothing_for_an_artifact_that_was_never_persisted(
        self, db_session: Session
    ) -> None:
        unsaved = detached_file(
            path="never/written.stl",
            original_filename="written.stl",
            sha256="sha-unsaved",
        )

        trash.hard_delete_file(db_session, unsaved)

    def test_part_group_promotes_a_surviving_choice_after_default_purge(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "three handles")
        first = build_stored_file(db_session, storage, model, filename="short.stl")
        second = build_stored_file(db_session, storage, model, filename="medium.stl")
        third = build_stored_file(db_session, storage, model, filename="long.stl")
        part_options.replace_for_model(
            db_session,
            model.id,
            [
                PartGroupWrite(
                    name="Handle",
                    options=[
                        PartOptionWrite(
                            file_id=first.id, name="Short", is_default=True
                        ),
                        PartOptionWrite(file_id=second.id, name="Medium"),
                        PartOptionWrite(file_id=third.id, name="Long"),
                    ],
                )
            ],
        )

        trash.hard_delete_file(db_session, first)
        db_session.commit()

        group = db_session.exec(
            select(PartGroup).where(PartGroup.model_id == model.id)
        ).one()
        choices = db_session.exec(
            select(PartOption)
            .where(PartOption.part_group_id == group.id)
            .order_by(PartOption.sort_order.asc())  # type: ignore[attr-defined]
        ).all()
        assert [(row.name, row.is_default) for row in choices] == [
            ("Medium", True),
            ("Long", False),
        ]

    def test_part_group_becomes_a_fixed_part_when_one_choice_survives(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "two handles")
        first = build_stored_file(db_session, storage, model, filename="short.stl")
        second = build_stored_file(db_session, storage, model, filename="long.stl")
        part_options.replace_for_model(
            db_session,
            model.id,
            [
                PartGroupWrite(
                    name="Handle",
                    options=[
                        PartOptionWrite(
                            file_id=first.id, name="Short", is_default=True
                        ),
                        PartOptionWrite(file_id=second.id, name="Long"),
                    ],
                )
            ],
        )

        trash.hard_delete_file(db_session, first)
        db_session.commit()

        group = db_session.exec(
            select(PartGroup).where(PartGroup.model_id == model.id)
        ).one()
        choice = db_session.exec(
            select(PartOption).where(PartOption.part_group_id == group.id)
        ).one()
        assert (choice.name, choice.is_default) == ("Long", True)

    def test_keeps_the_print_history_of_other_files(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "printed")
        purged = build_stored_file(db_session, storage, model, filename="a.gcode")
        keeper = build_stored_file(db_session, storage, model, filename="b.gcode")
        build_print_job(db_session, purged, state=PrintJobState.COMPLETED)
        kept_id = build_print_job(db_session, keeper, state=PrintJobState.COMPLETED).id

        trash.hard_delete_file(db_session, purged)
        db_session.commit()

        assert db_session.exec(select(PrintJob.id)).all() == [kept_id]


class TestHardDeleteDocument:
    def test_does_nothing_for_a_document_that_was_never_persisted(
        self, db_session: Session
    ) -> None:
        trash.hard_delete_document(
            db_session, Document(name="unsaved", kind=DocumentKind.MARKDOWN)
        )


class TestRestoreDocument:
    def test_restores_a_trashed_document(self, db_session: Session) -> None:
        document = Document(
            name="notes", kind=DocumentKind.MARKDOWN, deleted_at=utcnow()
        )
        db_session.add(document)
        db_session.commit()
        db_session.refresh(document)

        trash.restore_document(db_session, document)
        db_session.commit()

        db_session.refresh(document)
        assert (document.deleted_at, document.deleted_by) == (None, None)

    def test_refuses_while_a_purge_holds_the_claim(self, db_session: Session) -> None:
        document = Document(
            name="doomed", kind=DocumentKind.MARKDOWN, deleted_at=utcnow()
        )
        db_session.add(document)
        db_session.commit()
        db_session.refresh(document)
        trash._claim_purge(db_session, document)

        # The claim means a purge is mid-flight: its bytes may already be gone,
        # so restoring would produce a document that cannot be opened.
        with pytest.raises(trash.PurgeConflictError, match="storage_cleanup_blocked"):
            trash.restore_document(db_session, document)


class TestHardDeleteCollection:
    def test_does_nothing_for_a_collection_that_was_never_persisted(
        self, db_session: Session
    ) -> None:
        trash.hard_delete_collection(
            db_session, detached_collection(name="unsaved", slug="unsaved")
        )


class TestHardDeleteModel:
    def test_keeps_a_print_request_without_its_model_or_jobs(
        self, db_session: Session, storage
    ) -> None:
        shelf = build_collection(db_session)
        model = build_model(db_session, "Hook", collection=shelf)
        file = build_stored_file(db_session, storage, model, filename="hook.gcode")
        link = build_collection_share_link(
            db_session, shelf, build_user(db_session), allow_requests=True
        )
        request = build_print_request(
            db_session, link, model, state=PrintRequestState.ACCEPTED
        )
        job = build_print_job(db_session, file, state=PrintJobState.COMPLETED)
        build_print_request_job(db_session, request, job)

        trash.hard_delete_model(db_session, model, confirm_storage_risk=True)
        db_session.commit()

        db_session.expire_all()
        assert (request.model_id, request.model_name) == (None, "Hook")
        assert db_session.exec(select(PrintRequestJob)).all() == []

    def test_purge_removes_empty_multipart_parts(
        self, db_session: Session, storage
    ) -> None:
        owner = build_user(db_session, "multipart-purge-owner", superuser=True)
        aggregate = build_multipart_model(db_session, "Multipart lamp")
        member = build_model(db_session, "Lamp shade")
        build_stored_file(db_session, storage, member, filename="shade.stl")
        multipart_models.replace_parts(
            db_session,
            owner,
            aggregate,
            [MultipartPartWrite(name="Shade", model_ids=[member.id])],
        )

        trash.hard_delete_model(db_session, member, confirm_storage_risk=True)
        db_session.commit()

        assert (
            db_session.exec(
                select(MultipartModelChoice).where(
                    MultipartModelChoice.multipart_model_id == aggregate.id
                )
            ).all()
            == []
        )
        assert (
            db_session.exec(
                select(MultipartPart).where(
                    MultipartPart.multipart_model_id == aggregate.id
                )
            ).all()
            == []
        )

    def test_member_purge_promotes_the_surviving_legacy_option(
        self, db_session: Session, storage
    ) -> None:
        assembly = build_model(db_session, "lamp assembly")
        short = build_model(db_session, "short stem")
        long = build_model(db_session, "long stem")
        part_options.replace_for_model(
            db_session,
            assembly.id,
            [
                PartGroupWrite(
                    name="Stem",
                    options=[
                        PartOptionWrite(
                            model_id=short.id, name="Short", is_default=True
                        ),
                        PartOptionWrite(model_id=long.id, name="Long"),
                    ],
                )
            ],
        )

        trash.hard_delete_model(db_session, short)
        db_session.commit()

        group = db_session.exec(
            select(PartGroup).where(PartGroup.model_id == assembly.id)
        ).one()
        choice = db_session.exec(
            select(PartOption).where(PartOption.part_group_id == group.id)
        ).one()
        assert (choice.model_id, choice.name, choice.is_default) == (
            long.id,
            "Long",
            True,
        )

    def test_detaches_the_pending_import_that_produced_the_model(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "imported")
        owner = build_user(db_session, "importer")
        db_session.add(owner)
        db_session.commit()
        db_session.refresh(owner)
        item = InboxItem(
            owner_user_id=owner.id,
            source_kind=InboxSourceKind.URL,
            state=InboxItemState.COMPLETED,
            resulting_model_id=model.id,
        )
        db_session.add(item)
        db_session.commit()
        db_session.refresh(item)

        trash.hard_delete_model(db_session, model)
        db_session.commit()

        db_session.refresh(item)
        # The import history outlives the model, so the pointer is cleared
        # rather than the row being deleted with it.
        assert item.resulting_model_id is None
        assert db_session.get(InboxItem, item.id) is not None

    def test_does_nothing_for_a_model_that_was_never_persisted(
        self, db_session: Session
    ) -> None:
        trash.hard_delete_model(
            db_session,
            detached_model(name="unsaved", slug="unsaved", hash="hash-unsaved"),
        )


class TestHardDeleteExpiredModels:
    def test_purges_a_model_past_the_retention_window(
        self, db_session: Session, storage
    ) -> None:
        model = build_model(db_session, "expired")
        model.deleted_at = utcnow() - timedelta(days=2)
        db_session.add(model)
        db_session.commit()

        purged, _ = trash.hard_delete_expired_models(db_session, 1)

        assert purged == [model.id]

    def test_purges_nothing_when_retention_is_disabled(
        self, db_session: Session
    ) -> None:
        model = build_model(db_session, "kept-forever")
        model.deleted_at = utcnow() - timedelta(days=365)
        db_session.add(model)
        db_session.commit()

        # A negative retention is the operator saying "never empty the trash".
        purged, _ = trash.hard_delete_expired_models(db_session, -1)
        assert purged == []
        assert db_session.get(Model, model.id) is not None


class TestPurgePublicationLockOrder:
    def test_prepares_all_model_receipts_before_any_locator_lock(
        self, db_session, storage, monkeypatch
    ):
        from app.db.models import StorageDeleteIntent
        from app.modules.storage import storage_deletion

        model = build_model(db_session, "ordered purge")
        build_stored_file(db_session, storage, model, filename="one.stl")
        build_stored_file(db_session, storage, model, filename="two.stl")
        anchor_taken = False
        original_lock = storage_deletion.lock_publication_locator
        original_matches = storage.creation_matches

        def lock(*args, **kwargs):
            nonlocal anchor_taken
            anchor_taken = True
            return original_lock(*args, **kwargs)

        def matches(receipt):
            assert not anchor_taken, (
                "backend I/O performed while a locator anchor is retained"
            )
            return original_matches(receipt)

        monkeypatch.setattr(storage_deletion, "lock_publication_locator", lock)
        monkeypatch.setattr(storage, "creation_matches", matches)
        trash.hard_delete_model(db_session, model)
        db_session.commit()
        assert db_session.get(Model, model.id) is None
        assert len(db_session.exec(select(StorageDeleteIntent)).all()) == 2
