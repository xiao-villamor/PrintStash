"""SQLModel adapter for the shared Revision deletion operation.

Authorization and linked-source tombstones are checked here so non-HTTP callers
receive the same protection as the router. Stored bytes remain owned by trash.
"""

from __future__ import annotations

from types import TracebackType

from printstash_core.library import (
    RevisionDeletion,
    RevisionError,
    RevisionSnapshot,
    RevisionState,
    delete_revision,
)
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db import revision_choices
from app.db.models import CollectionRole, File, FileType, Model, User
from app.db.projections import content_changed
from app.db.scopes import live, trashed
from app.modules.identity import rbac
from app.modules.library.source_tombstones import record_source_tombstones
from app.modules.library.trash import (
    fence_revision_capture,
    review_unavailable_revision,
)
from app.modules.media.thumbnail_publication import represent_active_version


class SQLRevisionUnitOfWork:
    def __init__(self, session: Session, actor: User) -> None:
        self.session = session
        self.actor = actor
        self.model: Model | None = None
        self.files: dict[int, File] = {}

    def __enter__(self) -> SQLRevisionUnitOfWork:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self.session.rollback()

    def load(self, model_id: int) -> RevisionState:
        if self.actor.id is None or not self.actor.is_active:
            raise RevisionError("collection_permission_denied")
        model = revision_choices.lock_live_model(self.session, model_id)
        if model is None:
            raise RevisionError("model_not_found")
        current = revision_choices.current_actor(self.session, self.actor)
        if current is None:
            raise RevisionError("collection_permission_denied")
        role = rbac.effective_collection_role(
            self.session, current, model.collection_id
        )
        if not rbac.role_allows(role, CollectionRole.EDIT):
            raise RevisionError("collection_permission_denied")
        self.model = model
        files = self.session.exec(
            select(File)
            .where(File.model_id == model_id, live(File))
            .execution_options(populate_existing=True)
        ).all()
        snapshots = []
        for file in files:
            assert file.id is not None
            self.files[file.id] = file
            snapshots.append(
                RevisionSnapshot(
                    id=file.id,
                    version=file.version,
                    file_type=file.file_type.value,
                    is_recommended=file.is_recommended,
                    manual_promotion_only=file.manual_promotion_only,
                    design_version_id=file.design_version_id,
                )
            )
        return RevisionState(
            thumbnail_file_id=model.thumbnail_file_id,
            files=tuple(snapshots),
        )

    def apply(self, deletion: RevisionDeletion) -> None:
        assert self.model is not None
        file = self.files[deletion.file_id]
        fence_revision_capture(self.session, file)
        now = utcnow()
        file.deleted_at = now
        file.deleted_by = self.actor.id
        file.is_recommended = False
        record_source_tombstones(self.session, [file], "revision_trashed")
        self.session.add(file)
        # Clear the old partial unique-index entry before promotion.
        self.session.flush()
        review_unavailable_revision(self.session, file)
        if deletion.promote_file_id is not None:
            replacement = self.files[deletion.promote_file_id]
            replacement.is_recommended = True
            self.session.add(replacement)
        if deletion.clear_thumbnail:
            represent_active_version(self.session, self.model)
        self.model.updated_at = now
        self.session.add(self.model)
        content_changed(self.session, "model", [self.model.id])

    def commit(self) -> None:
        self.session.commit()

    def reconcile_trashed(self, state: RevisionState, file_id: int) -> None:
        assert self.model is not None
        previous = self.session.exec(
            select(File)
            .where(
                File.id == file_id,
                File.model_id == self.model.id,
                File.file_type == FileType.GCODE,
                trashed(File),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if previous is None:
            raise RevisionError("file_not_found")
        if previous.is_recommended:
            previous.is_recommended = False
        replacement_id = state.promotion_after(file_id, previous.design_version_id)
        if replacement_id is not None:
            self.files[replacement_id].is_recommended = True
            self.model.updated_at = utcnow()
            content_changed(self.session, "model", [self.model.id])


def trash_revision_from_admin(
    session: Session, actor: User, model_id: int, file_id: int
) -> None:
    with SQLRevisionUnitOfWork(session, actor) as unit:
        state = unit.load(model_id)
        if file_id in unit.files:
            unit.apply(state.deletion(file_id))
        else:
            unit.reconcile_trashed(state, file_id)
        unit.commit()


def remove_revision(
    session: Session, actor: User, model_id: int, file_id: int
) -> RevisionDeletion:
    return delete_revision(model_id, file_id, uow=SQLRevisionUnitOfWork(session, actor))
