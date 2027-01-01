"""Non-HTTP callers get the same authorized, atomic Revision deletion as the API."""

import pytest
from printstash_core.library import RevisionError
from printstash_core_testkit.revisions import REVISION_EXAMPLES
from sqlmodel import select

from app.core.errors import OperationError
from app.db.models import File, FileType, User
from app.modules.library.commands import update_file_revision
from app.modules.library.revisions import remove_revision
from app.schemas.models import FileRevisionUpdate


@pytest.fixture
def revision_database(tmp_path):
    from sqlalchemy import event
    from sqlmodel import Session, SQLModel, create_engine

    from tests.factories import build_file, build_model, build_user

    engine = create_engine(
        f"sqlite:///{tmp_path / 'revisions.sqlite'}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )

    @event.listens_for(engine, "connect")
    def configure(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        actor = build_user(session, superuser=True)
        model = build_model(session)
        first = build_file(session, model, file_type=FileType.GCODE, recommended=True)
        survivor = build_file(session, model, file_type=FileType.GCODE)
        newest = build_file(session, model, file_type=FileType.GCODE)
        identities = actor.id, model.id, first.id, survivor.id, newest.id
    try:
        yield engine, identities
    finally:
        engine.dispose()


class TestRevisionConcurrency:
    @pytest.mark.parametrize("operation", ["promote", "remove"])
    @pytest.mark.parametrize("revocation", ["disabled", "auth_version"])
    def test_refuses_a_revoked_editor(self, revision_database, operation, revocation):
        from sqlmodel import Session

        engine, (actor_id, model_id, first_id, target_id, _) = revision_database
        with Session(engine) as editor, Session(engine) as owner:
            actor = editor.get(User, actor_id)
            account = owner.get(User, actor_id)
            if revocation == "disabled":
                account.is_active = False
            else:
                account.auth_version += 1
            owner.commit()
            assert actor.is_active
            if operation == "remove":
                with pytest.raises(RevisionError, match="collection_permission_denied"):
                    remove_revision(editor, actor, model_id, target_id)
            else:
                with pytest.raises(
                    OperationError, match="collection_permission_denied"
                ):
                    update_file_revision(
                        model_id,
                        target_id,
                        FileRevisionUpdate(is_recommended=True),
                        actor,
                        editor,
                    )

        with Session(engine) as check:
            assert check.get(File, first_id).is_recommended is True
            target = check.get(File, target_id)
            assert target.deleted_at is None
            assert target.is_recommended is False

    def test_retries_a_rolled_back_promotion(self, revision_database, monkeypatch):
        from sqlmodel import Session

        from app.db.models import Model

        engine, (actor_id, model_id, first_id, target_id, newest_id) = revision_database
        change = FileRevisionUpdate(is_recommended=True, revision_notes="retry")

        def choices(session):
            return {
                row.id: (row.is_recommended, row.revision_notes)
                for row in session.exec(select(File))
            }

        promoted = {
            first_id: (False, None),
            target_id: (True, "retry"),
            newest_id: (False, None),
        }
        with Session(engine) as editor:
            before = choices(editor)
            timestamp = editor.get(Model, model_id).updated_at
            actor = editor.get(User, actor_id)

            def refuse_commit():
                editor.flush()
                assert choices(editor) == promoted
                raise RuntimeError("commit refused")

            with monkeypatch.context() as patch:
                patch.setattr(editor, "commit", refuse_commit)
                with pytest.raises(RuntimeError, match="commit refused"):
                    update_file_revision(model_id, target_id, change, actor, editor)

            assert not editor.in_transaction()
            with Session(engine) as check:
                assert choices(check) == before
                assert check.get(Model, model_id).updated_at == timestamp
            update_file_revision(model_id, target_id, change, actor, editor)

        with Session(engine) as check:
            assert choices(check) == promoted

    def test_promotion_serializes_with_deletion_of_its_target(self, revision_database):
        import sqlite3

        from sqlalchemy import event
        from sqlalchemy.exc import OperationalError
        from sqlmodel import Session

        engine, (actor_id, model_id, first_id, target_id, newest_id) = revision_database
        attempts = []
        with Session(engine) as editor, Session(engine) as deleter:
            deleter.connection().exec_driver_sql("PRAGMA busy_timeout=0")

            @event.listens_for(editor, "loaded_as_persistent")
            def delete_on_read(_session, row):
                if not isinstance(row, File) or row.id != target_id:
                    return
                try:
                    remove_revision(
                        deleter, deleter.get(User, actor_id), model_id, target_id
                    )
                except OperationalError as error:
                    assert error.orig.sqlite_errorcode == sqlite3.SQLITE_BUSY
                    attempts.append("blocked")
                else:
                    attempts.append("committed")

            update_file_revision(
                model_id,
                target_id,
                FileRevisionUpdate(is_recommended=True),
                editor.get(User, actor_id),
                editor,
            )
            assert attempts == ["blocked"]
            remove_revision(deleter, deleter.get(User, actor_id), model_id, target_id)

        with Session(engine) as check:
            assert {
                row.id: (row.deleted_at is None, row.is_recommended)
                for row in check.exec(select(File))
            } == {
                first_id: (True, False),
                target_id: (False, False),
                newest_id: (True, True),
            }

    def test_rejects_a_preloaded_target_deleted_by_another_session(
        self, revision_database
    ):
        from sqlmodel import Session

        engine, (actor_id, model_id, first_id, target_id, _) = revision_database
        with Session(engine) as editor, Session(engine) as other:
            cached = editor.get(File, target_id)
            assert cached.deleted_at is None
            remove_revision(other, other.get(User, actor_id), model_id, target_id)
            with pytest.raises(OperationError, match="file_not_found"):
                update_file_revision(
                    model_id,
                    target_id,
                    FileRevisionUpdate(is_recommended=True),
                    editor.get(User, actor_id),
                    editor,
                )

        with Session(engine) as check:
            assert check.get(File, first_id).is_recommended is True
            assert check.get(File, target_id).is_recommended is False

    def test_replaces_a_newer_choice_despite_preloaded_flags(self, revision_database):
        from sqlmodel import Session

        engine, (actor_id, model_id, first_id, target_id, _) = revision_database
        with Session(engine) as editor, Session(engine) as other:
            cached = editor.exec(select(File)).all()
            assert [row.id for row in cached if row.is_recommended] == [first_id]
            for session, chosen in ((other, target_id), (editor, first_id)):
                update_file_revision(
                    model_id,
                    chosen,
                    FileRevisionUpdate(is_recommended=True),
                    session.get(User, actor_id),
                    session,
                )

        with Session(engine) as check:
            assert [
                row.id for row in check.exec(select(File)) if row.is_recommended
            ] == [first_id]

    def test_repeated_admin_delete_after_another_commit(self, revision_database):
        from sqlmodel import Session

        from app.api.v1.admin import admin_delete_resource

        engine, (actor_id, _, first_id, _, newest_id) = revision_database
        with Session(engine) as stale, Session(engine) as other:
            cached = stale.get(File, first_id)
            assert cached.deleted_at is None
            for session in (other, stale):
                result = admin_delete_resource(
                    "files",
                    first_id,
                    hard=False,
                    confirm_storage_risk=False,
                    current_user=session.get(User, actor_id),
                    session=session,
                )
                assert result.status_code == 204
        with Session(engine) as session:
            assert session.get(File, first_id).deleted_at is not None
            assert session.get(File, newest_id).is_recommended is True

    def test_sqlite_deletions_serialize_before_choosing_the_survivor(
        self, revision_database, monkeypatch
    ):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from sqlmodel import Session

        from app.modules.library.revisions import SQLRevisionUnitOfWork

        engine, (actor_id, model_id, first_id, survivor_id, newest_id) = (
            revision_database
        )
        first_loaded, second_finished = Event(), Event()
        apply = SQLRevisionUnitOfWork.apply

        def pause_after_snapshot(unit, deletion):
            if deletion.file_id == first_id:
                first_loaded.set()
                # A serialized second writer cannot finish until this operation
                # commits. Without the write lock it removes our chosen survivor
                # during this pause, exposing a lost recommendation deterministically.
                second_finished.wait(timeout=1)
            apply(unit, deletion)

        monkeypatch.setattr(SQLRevisionUnitOfWork, "apply", pause_after_snapshot)

        def delete(file_id):
            with Session(engine) as session:
                actor = session.get(User, actor_id)
                try:
                    remove_revision(session, actor, model_id, file_id)
                finally:
                    if file_id == newest_id:
                        second_finished.set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(delete, first_id)
            assert first_loaded.wait(timeout=5)
            second = executor.submit(delete, newest_id)
            first.result(timeout=10)
            second.result(timeout=10)

        with Session(engine) as session:
            assert session.get(File, first_id).deleted_at is not None
            assert session.get(File, newest_id).deleted_at is not None
            assert session.get(File, survivor_id).is_recommended is True

    def test_a_preloaded_session_refreshes_recommendations_after_another_commit(
        self, revision_database
    ):
        from sqlmodel import Session

        engine, (actor_id, model_id, first_id, survivor_id, newest_id) = (
            revision_database
        )
        with Session(engine) as stale, Session(engine) as other:
            cached = stale.get(File, newest_id)
            assert cached.is_recommended is False
            actor = other.get(User, actor_id)
            remove_revision(other, actor, model_id, first_id)

            remove_revision(stale, stale.get(User, actor_id), model_id, newest_id)

        with Session(engine) as session:
            assert session.get(File, newest_id).deleted_at is not None
            assert session.get(File, survivor_id).is_recommended is True


class TestRemoveRevision:
    def test_keeps_an_experimental_survivor_unselected(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        current = make_file(model, recommended=True)
        experiment = make_file(model, manual_promotion_only=True)

        remove_revision(db_session, actor, model.id, current.id)

        db_session.refresh(experiment)
        assert not experiment.is_recommended

    def test_restoring_an_experimental_revision_requires_a_new_choice(
        self, db_session, make_model, make_file
    ):
        from app.modules.library.trash import restore_resource

        experiment = make_file(make_model(), manual_promotion_only=True, trashed=True)

        restore_resource(db_session, experiment)

        db_session.refresh(experiment)
        assert experiment.deleted_at is None
        assert not experiment.is_recommended

    def test_promotes_the_newest_surviving_revision(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        old = make_file(model, recommended=True)
        newest = make_file(model, version=3)
        middle = make_file(model, version=2)

        remove_revision(db_session, actor, model.id, old.id)

        db_session.refresh(middle)
        db_session.refresh(newest)
        assert middle.is_recommended is False
        assert newest.is_recommended is True

    def test_records_the_actor_on_the_retained_row(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        file = make_file(model)

        remove_revision(db_session, actor, model.id, file.id)

        db_session.refresh(file)
        assert file.deleted_at is not None
        assert file.deleted_by == actor.id

    def test_denies_an_actor_without_edit_permission(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user()
        model = make_model()
        file = make_file(model)

        with pytest.raises(RevisionError, match="collection_permission_denied"):
            remove_revision(db_session, actor, model.id, file.id)

        db_session.refresh(file)
        assert file.deleted_at is None

    def test_rejects_a_trashed_model(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model(trashed=True)
        file = make_file(model)

        with pytest.raises(RevisionError, match="model_not_found"):
            remove_revision(db_session, actor, model.id, file.id)

        db_session.refresh(file)
        assert file.deleted_at is None

    def test_does_not_promote_a_trashed_revision(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        old = make_file(model, recommended=True)
        newest = make_file(model, trashed=True)

        remove_revision(db_session, actor, model.id, old.id)

        db_session.refresh(newest)
        assert newest.is_recommended is False

    def test_refuses_a_file_under_another_model(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        other = make_model()
        file = make_file(other)

        with pytest.raises(RevisionError, match="file_not_found"):
            remove_revision(db_session, actor, model.id, file.id)

        db_session.refresh(file)
        assert file.deleted_at is None

    def test_refuses_a_mesh(self, db_session, make_user, make_model, make_file):
        actor = make_user(superuser=True)
        model = make_model()
        file = make_file(model, file_type=FileType.STL)

        with pytest.raises(RevisionError, match="revision_not_supported"):
            remove_revision(db_session, actor, model.id, file.id)

        assert (
            db_session.exec(select(File).where(File.id == file.id)).one().deleted_at
            is None
        )


class TestSharedRevisionContract:
    @pytest.mark.parametrize(
        "example", REVISION_EXAMPLES, ids=lambda example: example.name
    )
    def test_shared_business_contract(
        self, example, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True)
        model = make_model()
        rows = []
        for version, file_type, recommended, trashed in example.files:
            row = make_file(
                model,
                version=version,
                file_type=FileType(file_type),
                recommended=recommended,
                trashed=trashed,
            )
            rows.append(row)
        if example.thumbnail_index is not None:
            model.thumbnail_file_id = rows[example.thumbnail_index].id
            model.thumbnail_path = "existing-cover.png"
            db_session.add(model)
            db_session.commit()
        target = rows[0]
        if example.error:
            with pytest.raises(RevisionError, match=example.error):
                remove_revision(db_session, actor, model.id, target.id)
            db_session.refresh(target)
            assert (target.deleted_at is not None) == example.files[0][3]
            return

        remove_revision(db_session, actor, model.id, target.id)

        db_session.expire_all()
        assert target.deleted_at is not None
        assert target.deleted_by == actor.id
        recommended = [
            row.version for row in rows if row.is_recommended and row.deleted_at is None
        ]
        assert recommended == (
            [] if example.recommended_version is None else [example.recommended_version]
        )
        assert (model.thumbnail_path is not None) == example.thumbnail_survives
        assert model.thumbnail_file_id == (
            rows[example.thumbnail_index].id if example.thumbnail_survives else None
        )


class TestRevisionTransaction:
    def test_inactive_actor_cannot_invoke_the_command(
        self, db_session, make_user, make_model, make_file
    ):
        actor = make_user(superuser=True, active=False)
        model = make_model()
        file = make_file(model)

        with pytest.raises(RevisionError, match="collection_permission_denied"):
            remove_revision(db_session, actor, model.id, file.id)

        db_session.refresh(file)
        assert file.deleted_at is None

    def test_linked_revision_records_a_source_tombstone(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_external_library,
        tmp_path,
    ):
        from app.db.models import ExternalLibraryTombstone

        actor = make_user(superuser=True)
        source = make_external_library(tmp_path)
        model = make_model()
        file = make_file(
            model, external=True, external_library_id=source.id, source_key="part.gcode"
        )

        remove_revision(db_session, actor, model.id, file.id)

        tombstone = db_session.exec(select(ExternalLibraryTombstone)).one()
        assert tombstone.library_id == source.id
        assert tombstone.source_key == "part.gcode"
        assert tombstone.reason == "revision_trashed"

    def test_failed_commit_rolls_back_the_whole_revision_change(
        self,
        db_session,
        make_user,
        make_model,
        make_file,
        make_external_library,
        tmp_path,
        monkeypatch,
    ):
        from app.db.models import ExternalLibraryTombstone

        actor = make_user(superuser=True)
        source = make_external_library(tmp_path)
        model = make_model()
        file = make_file(
            model,
            recommended=True,
            external=True,
            external_library_id=source.id,
            source_key="part.gcode",
        )
        survivor = make_file(model)
        model.thumbnail_file_id = file.id
        model.thumbnail_path = "original-cover.png"
        db_session.add(model)
        db_session.commit()

        def fail_commit():
            raise OSError("commit unavailable")

        monkeypatch.setattr(db_session, "commit", fail_commit)

        with pytest.raises(OSError, match="commit unavailable"):
            remove_revision(db_session, actor, model.id, file.id)

        db_session.expire_all()
        assert file.deleted_at is None
        assert file.is_recommended is True
        assert survivor.is_recommended is False
        assert model.thumbnail_file_id == file.id
        assert model.thumbnail_path == "original-cover.png"
        assert db_session.exec(select(ExternalLibraryTombstone)).all() == []
