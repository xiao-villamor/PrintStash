"""Design Versions: where an Artifact's design state lives, and which is active.

A Model is the permanent identity. Its Design Versions are immutable design
states joined by an append-only ancestry graph; every Artifact belongs to one
of them. This module owns the three decisions every writer shares:

* which version an incoming Artifact belongs to (:func:`place_artifact`),
  called inside the transaction that records the Artifact, so a version is
  never visible without its primary file;
* which Model and version own a source digest (:func:`model_for_source`),
  the single lookup ingestion uses to recognise known bytes;
* which version the library shows (:func:`activate`), changed only by an
  explicit request and never by an upload or a print;
* which version may be taken back (:func:`remove_version`): only one that
  nothing depends on, so the history others build on is never rewritten.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict

from printstash_core.library import DesignHistoryError, validate_parents
from sqlalchemy import case, delete, func, update
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.affected import affected
from app.db.models import (
    CollectionRole,
    DesignSourceHash,
    DesignVersion,
    DesignVersionOrigin,
    DesignVersionParent,
    File,
    FileType,
    Model,
    PrintJob,
    ShareLink,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.administration import audit
from app.modules.identity import rbac
from app.modules.library import trash
from app.modules.media.thumbnail_publication import represent_active_version
from app.runtime.maintenance import guarded_destructive_operation
from app.schemas.design_versions import DesignVersionPreflightRead

SLICED_TYPES = frozenset({FileType.GCODE, FileType.RESIN})


@dataclass(frozen=True)
class SourceDesign:
    """The version that owns ``sha256``: the digest the Model was resolved by.

    A Model's first Artifact creates v1 and binds the digest to it. Later
    Artifacts with the same digest (a reimport, a G-code sliced from known
    geometry) join the version the digest names. A Model that already has
    versions but none for this digest is ambiguous and is refused.
    """

    sha256: str


@dataclass(frozen=True)
class ExistingDesign:
    """A version the caller chose explicitly."""

    version_id: int


@dataclass(frozen=True)
class NewDesign:
    """A new version founded by its primary geometry ``source_sha256``."""

    parent_ids: tuple[int, ...]
    source_sha256: str
    label: str | None = None
    notes: str | None = None
    created_by: int | None = None


DesignTarget = SourceDesign | ExistingDesign | NewDesign


def revision_target(
    session: Session, model_id: int, version_id: int | None
) -> DesignTarget:
    """The version a G-code Revision added to a Model joins.

    An explicit choice wins, if it is an open version of this Model. A Model
    with one version (or none yet) has no ambiguity; a Model with several
    versions must be told, because a Revision sliced from one design is never
    assigned to another by guesswork.
    """
    if version_id is not None:
        if version_of(session, model_id, version_id).archived_at is not None:
            raise OperationError("design_version_archived", kind=ErrorKind.CONFLICT)
        return ExistingDesign(version_id)
    versions = session.exec(
        select(DesignVersion.id).where(DesignVersion.model_id == model_id).limit(2)
    ).all()
    if len(versions) > 1:
        raise OperationError("design_version_required")
    if versions:
        assert versions[0] is not None
        return ExistingDesign(versions[0])
    model = session.get(Model, model_id)
    if model is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    return SourceDesign(model.hash)


def check_new_version(
    session: Session,
    model_id: int,
    parent_ids: tuple[int, ...],
    source_sha256: str | None,
    actor: User | None = None,
) -> None:
    """Check a requested version before its bytes move; recording checks again."""
    existing = dict(
        session.exec(
            select(DesignVersion.id, DesignVersion.number).where(
                DesignVersion.model_id == model_id
            )
        ).all()
    )
    try:
        validate_parents(existing, parent_ids)
    except DesignHistoryError as exc:
        raise OperationError(exc.code) from exc
    if source_sha256 is not None:
        claim_source(session, model_id, source_sha256, actor)


def model_for_source(session: Session, sha256: str) -> Model | None:
    """The Model that owns a source digest, by its identity row.

    ``Model.hash`` remains the creation key and is consulted only for a Model
    whose identity row predates this table being complete, so a reimport
    never forks an existing Model.
    """
    owner = session.get(DesignSourceHash, sha256)
    if owner is not None:
        return session.get(Model, owner.model_id)
    return session.exec(select(Model).where(Model.hash == sha256)).first()


def source_owner(session: Session, sha256: str) -> tuple[int, int | None] | None:
    """``(model_id, design_version_id)`` owning a digest, when one does."""
    owner = session.get(DesignSourceHash, sha256)
    if owner is not None:
        return owner.model_id, owner.design_version_id
    model = session.exec(select(Model).where(Model.hash == sha256)).first()
    return None if model is None or model.id is None else (model.id, None)


def record_model_source(session: Session, model: Model) -> None:
    """Stage the identity row of a Model being created; the caller commits.

    The version stays unbound until the Model's first Artifact creates v1.
    """
    assert model.id is not None
    session.add(DesignSourceHash(sha256=model.hash, model_id=model.id))


def place_artifact(
    session: Session, model_id: int, target: DesignTarget, file_type: FileType
) -> DesignVersion:
    """Resolve, or create, the version an Artifact being recorded joins.

    Runs inside the caller's recording transaction. The Model row is written
    first so concurrent writers serialize here before reading the history.
    """
    _lock_model(session, model_id)
    if isinstance(target, ExistingDesign):
        version = version_of(session, model_id, target.version_id)
        if version.archived_at is not None:
            raise OperationError("design_version_archived", kind=ErrorKind.CONFLICT)
        return version
    if isinstance(target, NewDesign):
        if file_type in SLICED_TYPES:
            raise OperationError("design_version_geometry_required")
        return _create(session, model_id, target)
    owner = session.get(DesignSourceHash, target.sha256)
    if owner is not None and owner.model_id != model_id:
        raise OperationError("design_source_conflict", kind=ErrorKind.CONFLICT)
    if owner is not None and owner.design_version_id is not None:
        return version_of(session, model_id, owner.design_version_id)
    if _has_versions(session, model_id):
        raise OperationError("design_version_required")
    return _create_first(session, model_id, target.sha256)


def _lock_model(session: Session, model_id: int) -> None:
    locked = affected(
        session,
        update(Model)
        .where(col(Model.id) == model_id)
        .values(next_design_version_number=col(Model.next_design_version_number)),
    )
    if locked != 1:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)


def version_of(session: Session, model_id: int, version_id: int) -> DesignVersion:
    version = session.get(DesignVersion, version_id)
    if version is None or version.model_id != model_id:
        raise OperationError("design_version_not_found", kind=ErrorKind.NOT_FOUND)
    return version


def _has_versions(session: Session, model_id: int) -> bool:
    return (
        session.exec(
            select(DesignVersion.id).where(DesignVersion.model_id == model_id).limit(1)
        ).first()
        is not None
    )


def _allocate_number(session: Session, model_id: int) -> int:
    """Reserve the next version number in the recording transaction.

    The floor keeps numbering monotonic for rows written without the counter
    (an import that recorded explicit numbers), so a number is never reused.
    """
    floor = (
        select(func.coalesce(func.max(DesignVersion.number) + 1, 1))
        .where(DesignVersion.model_id == model_id)
        .scalar_subquery()
    )
    reserved = case(
        (Model.next_design_version_number < floor, floor),
        else_=Model.next_design_version_number,
    )
    next_value = session.execute(
        update(Model)
        .where(col(Model.id) == model_id)
        .values(next_design_version_number=reserved + 1)
        .returning(col(Model.next_design_version_number))
    ).scalar_one()
    return int(next_value) - 1


def _insert_version(
    session: Session,
    model_id: int,
    *,
    origin: DesignVersionOrigin,
    label: str | None,
    notes: str | None,
    created_by: int | None,
) -> DesignVersion:
    version = DesignVersion(
        model_id=model_id,
        number=_allocate_number(session, model_id),
        label=label,
        notes=notes,
        origin=origin,
        created_by=created_by,
    )
    session.add(version)
    session.flush()
    return version


def _create_first(session: Session, model_id: int, sha256: str) -> DesignVersion:
    """Create v1, make it active, and bind the Model's unbound identities."""
    model = session.get(Model, model_id)
    assert model is not None
    version = _insert_version(
        session,
        model_id,
        origin=DesignVersionOrigin.CREATED,
        label=None,
        notes=None,
        created_by=model.created_by,
    )
    assert version.id is not None
    session.execute(
        update(DesignSourceHash)
        .where(
            col(DesignSourceHash.model_id) == model_id,
            col(DesignSourceHash.design_version_id).is_(None),
        )
        .values(design_version_id=version.id)
    )
    if session.get(DesignSourceHash, sha256) is None:
        session.add(
            DesignSourceHash(
                sha256=sha256, model_id=model_id, design_version_id=version.id
            )
        )
    session.execute(
        update(ShareLink)
        .where(
            col(ShareLink.model_id) == model_id,
            col(ShareLink.design_version_id).is_(None),
        )
        .values(design_version_id=version.id)
    )
    _point_active(session, model, version)
    return version


def _create(session: Session, model_id: int, target: NewDesign) -> DesignVersion:
    """Create a version with its ancestry and claim its geometry's digest."""
    actor = None if target.created_by is None else session.get(User, target.created_by)
    check_new_version(session, model_id, target.parent_ids, None)
    identity = claim_source(session, model_id, target.source_sha256, actor)
    parents = target.parent_ids
    version = _insert_version(
        session,
        model_id,
        origin=DesignVersionOrigin.CREATED,
        label=target.label,
        notes=target.notes,
        created_by=target.created_by,
    )
    assert version.id is not None
    for position, parent_id in enumerate(parents):
        session.add(
            DesignVersionParent(
                model_id=model_id,
                version_id=version.id,
                parent_version_id=parent_id,
                position=position,
            )
        )
    session.add(
        DesignSourceHash(
            sha256=identity,
            model_id=model_id,
            design_version_id=version.id,
        )
    )
    if not parents:
        model = session.get(Model, model_id)
        assert model is not None
        _point_active(session, model, version)
    session.flush()
    return version


def _hidden_from(session: Session, actor: User | None, owner: Model) -> bool:
    return actor is not None and not rbac.role_allows(
        rbac.effective_collection_role(session, actor, owner.collection_id),
        CollectionRole.VIEW,
    )


def _beside_hidden_owner(model_id: int, sha256: str) -> str:
    """The identity geometry takes in a Model when a hidden one owns its digest."""
    return hashlib.sha256(f"own-version-v1:{model_id}:{sha256}".encode()).hexdigest()


def _held_version(
    session: Session, model_id: int, sha256: str
) -> tuple[bool, int | None]:
    """Whether this Model already holds the geometry, and in which version."""
    for identity in (sha256, _beside_hidden_owner(model_id, sha256)):
        owner = session.get(DesignSourceHash, identity)
        if owner is not None and owner.model_id == model_id:
            return True, owner.design_version_id
    present = session.exec(
        select(File.design_version_id)
        .where(File.model_id == model_id, File.sha256 == sha256, live(File))
        .order_by(col(File.id))
        .limit(1)
    ).all()
    if present:
        return True, present[0]
    legacy = session.exec(
        select(Model.id).where(Model.id == model_id, Model.hash == sha256)
    ).first()
    return legacy is not None, None


def claim_source(
    session: Session, model_id: int, sha256: str, actor: User | None = None
) -> str:
    """Refuse geometry some version already owns; return the identity to record.

    An owner *actor* may not see never refuses it, or the refusal would tell that
    it exists: the geometry is recorded under an identity of its own. The identity
    primary key is the final arbiter of a concurrent claim; this check turns the
    common case into a precise error before any row is staged.
    """
    if _held_version(session, model_id, sha256)[0]:
        raise OperationError("design_version_duplicate", kind=ErrorKind.CONFLICT)
    owner = model_for_source(session, sha256)
    if owner is None:
        return sha256
    if _hidden_from(session, actor, owner):
        return _beside_hidden_owner(model_id, sha256)
    raise OperationError("design_source_conflict", kind=ErrorKind.CONFLICT)


def _point_active(session: Session, model: Model, version: DesignVersion) -> None:
    model.active_design_version_id = version.id
    model.updated_at = utcnow()
    session.add(model)
    content_changed(session, "model", [model.id])


def versions_with_live_gcode(session: Session, model_id: int) -> set[int]:
    """The versions of a Model that hold at least one live G-code Revision."""
    from app.db.scopes import live

    return set(
        session.exec(
            select(File.design_version_id)
            .where(
                File.model_id == model_id,
                File.file_type == FileType.GCODE,
                live(File),
            )
            .distinct()
        ).all()
    )


def _editable_model(session: Session, actor: User, model_id: int) -> Model:
    model = session.exec(select(Model).where(Model.id == model_id, live(Model))).first()
    if model is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    rbac.require_model_collection_role(
        session, actor, model.collection_id, CollectionRole.EDIT
    )
    return model


def activate(
    session: Session,
    actor: User,
    model_id: int,
    version_id: int,
    *,
    expected_active_version_id: int,
) -> Model:
    """Make one version the one the library shows; the caller's only switch.

    Compare-and-set on the active pointer: two people activating different
    versions from the same screen cannot both win. Queued and finished print
    jobs keep the exact Artifacts they named; nothing is copied or moved.
    """
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        model = _editable_model(session, actor, model_id)
        version = version_of(session, model_id, version_id)
        if version.archived_at is not None:
            raise OperationError("design_version_archived", kind=ErrorKind.CONFLICT)
        if model.active_design_version_id == version_id:
            session.rollback()
            return model
        claimed = affected(
            session,
            update(Model)
            .where(
                col(Model.id) == model_id,
                col(Model.active_design_version_id) == expected_active_version_id,
            )
            .values(active_design_version_id=version_id, updated_at=utcnow())
            .execution_options(synchronize_session=False),
        )
        if claimed != 1:
            raise OperationError(
                "design_version_active_changed", kind=ErrorKind.CONFLICT
            )
        session.refresh(model)
        represent_active_version(session, model)
        content_changed(session, "model", [model_id])
        session.commit()
    audit.record(
        session,
        action="model.design_version.activate",
        resource_type="model",
        resource_id=model_id,
        diff={"from": expected_active_version_id, "to": version_id},
        actor_id=actor.id,
    )
    session.refresh(model)
    return model


def update_version(
    session: Session,
    actor: User,
    model_id: int,
    version_id: int,
    *,
    fields: set[str],
    label: str | None,
    notes: str | None,
    archived: bool | None,
) -> DesignVersion:
    """Edit a version's description or archive it; its contents never change."""
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        model = _editable_model(session, actor, model_id)
        version = version_of(session, model_id, version_id)
        if "label" in fields:
            version.label = label.strip() if label and label.strip() else None
        if "notes" in fields:
            version.notes = notes.strip() if notes and notes.strip() else None
        if "archived" in fields and archived is not None:
            if archived and model.active_design_version_id == version_id:
                raise OperationError(
                    "design_version_active_archive", kind=ErrorKind.CONFLICT
                )
            version.archived_at = (
                (version.archived_at or utcnow()) if archived else None
            )
        session.add(version)
        model.updated_at = utcnow()
        session.add(model)
        content_changed(session, "model", [model_id])
        session.commit()
        session.refresh(version)
        return version


@guarded_destructive_operation
def remove_version(
    session: Session,
    actor: User,
    model_id: int,
    version_id: int,
    *,
    confirm_storage_risk: bool = False,
) -> tuple[int, ...]:
    """Take back a version nothing depends on, giving its geometry back.

    A mistaken upload would otherwise own its file forever: the digest stays
    bound to this Model, so the file could not found a version of the Model it
    belongs to. Only a version with no stake in the history may go: not the
    active one, not one another version is based on, and not one with
    Revisions, prints or a share link. Its files are purged the way the trash
    purges them, its digests are released, and its number is never reused.
    Returns the storage delete intents the caller finishes after the commit.
    """
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        model = _editable_model(session, actor, model_id)
        _lock_model(session, model_id)
        version = version_of(session, model_id, version_id)
        number = version.number
        if model.active_design_version_id == version_id:
            raise OperationError(
                "design_version_active_remove", kind=ErrorKind.CONFLICT
            )
        if _first(
            session,
            select(DesignVersionParent.version_id).where(
                DesignVersionParent.parent_version_id == version_id
            ),
        ):
            raise OperationError("design_version_has_children", kind=ErrorKind.CONFLICT)
        files = list(
            session.exec(select(File).where(File.design_version_id == version_id))
        )
        if any(row.file_type in SLICED_TYPES for row in files):
            raise OperationError(
                "design_version_has_revisions", kind=ErrorKind.CONFLICT
            )
        if files and _first(
            session,
            select(PrintJob.id).where(
                col(PrintJob.file_id).in_([row.id for row in files])
            ),
        ):
            raise OperationError("design_version_has_prints", kind=ErrorKind.CONFLICT)
        if _first(
            session,
            select(ShareLink.id).where(ShareLink.design_version_id == version_id),
        ):
            raise OperationError("design_version_shared", kind=ErrorKind.CONFLICT)

        prepared = trash.prepare_purge_deletions(
            session, files, confirm_storage_risk=confirm_storage_risk
        )
        for row in files:
            trash.hard_delete_file(
                session,
                row,
                maintain_revision_invariant=False,
                ownership_preflighted=True,
                confirm_storage_risk=confirm_storage_risk,
                prepared_deletions=prepared,
            )
        session.exec(
            delete(DesignSourceHash).where(
                col(DesignSourceHash.design_version_id) == version_id
            )
        )
        session.exec(
            delete(DesignVersionParent).where(
                col(DesignVersionParent.version_id) == version_id
            )
        )
        session.delete(version)
        model.updated_at = utcnow()
        session.add(model)
        content_changed(session, "model", [model_id])
        intents = trash.enqueue_purge_deletions(session, prepared)
        session.commit()
    audit.record(
        session,
        action="model.design_version.remove",
        resource_type="model",
        resource_id=model_id,
        diff={"version": number},
        actor_id=actor.id,
    )
    return intents


def _first[T](session: Session, statement: SelectOfScalar[T]) -> bool:
    return session.exec(statement.limit(1)).first() is not None


def preflight(
    session: Session,
    actor: User,
    model_id: int,
    *,
    sha256: str,
    parent_ids: tuple[int, ...],
) -> DesignVersionPreflightRead:
    """Answer whether geometry could found a new version, before its upload.

    A digest owned by a Model the caller cannot view is available: nothing here
    tells that the other Model exists.
    """
    _editable_model(session, actor, model_id)
    check_new_version(session, model_id, parent_ids, None)
    held, version_id = _held_version(session, model_id, sha256)
    if held:
        version = None if version_id is None else session.get(DesignVersion, version_id)
        return DesignVersionPreflightRead(
            status="duplicate",
            design_version_id=None if version is None else version.id,
            design_version_number=None if version is None else version.number,
            model_id=model_id,
        )
    owner = model_for_source(session, sha256)
    if owner is None or _hidden_from(session, actor, owner):
        return DesignVersionPreflightRead(status="available")
    if owner.deleted_at is not None:
        return DesignVersionPreflightRead(status="conflict")
    return DesignVersionPreflightRead(
        status="conflict", model_id=owner.id, model_name=owner.name
    )


class PortableVersion(TypedDict):
    """One Design Version in the portable archive shape."""

    source_id: int
    number: int
    label: str | None
    notes: str | None
    origin: str
    archived: bool
    parent_source_ids: list[int]
    source_hashes: list[str]


class ImportedVersion(Protocol):
    """One validated Design Version read from a portable archive."""

    @property
    def source_id(self) -> int: ...
    @property
    def number(self) -> int: ...
    @property
    def label(self) -> str | None: ...
    @property
    def notes(self) -> str | None: ...
    @property
    def origin(self) -> str: ...
    @property
    def archived(self) -> bool: ...
    @property
    def parent_source_ids(self) -> list[int]: ...
    @property
    def source_hashes(self) -> list[str]: ...


def portable_histories(
    session: Session, model_ids: SelectOfScalar[int]
) -> dict[int, list[PortableVersion]]:
    """Every Design Version of the given Models in the portable archive shape."""
    versions = session.exec(
        select(DesignVersion)
        .where(col(DesignVersion.model_id).in_(model_ids))
        .order_by(col(DesignVersion.model_id), col(DesignVersion.number))
    ).all()
    parents: dict[int, list[int]] = {}
    for version_id, parent_id in session.exec(
        select(DesignVersionParent.version_id, DesignVersionParent.parent_version_id)
        .where(col(DesignVersionParent.model_id).in_(model_ids))
        .order_by(
            col(DesignVersionParent.version_id), col(DesignVersionParent.position)
        )
    ).all():
        parents.setdefault(version_id, []).append(parent_id)
    hashes: dict[int, list[str]] = {}
    for version_id, digest in session.exec(
        select(DesignSourceHash.design_version_id, DesignSourceHash.sha256)
        .where(
            col(DesignSourceHash.model_id).in_(model_ids),
            col(DesignSourceHash.design_version_id).is_not(None),
        )
        .order_by(col(DesignSourceHash.sha256))
    ).all():
        assert version_id is not None
        hashes.setdefault(version_id, []).append(digest)
    histories: dict[int, list[PortableVersion]] = {}
    for version in versions:
        assert version.id is not None
        histories.setdefault(version.model_id, []).append(
            PortableVersion(
                source_id=version.id,
                number=version.number,
                label=version.label,
                notes=version.notes,
                origin=version.origin.value,
                archived=version.archived_at is not None,
                parent_source_ids=parents.get(version.id, []),
                source_hashes=hashes.get(version.id, [])[:64],
            )
        )
    return histories


def import_history(
    session: Session,
    model: Model,
    versions: Sequence[ImportedVersion],
    *,
    active_source_id: int | None,
    created_by: int | None,
) -> dict[int, int]:
    """Recreate an archive's Design Versions on *model*; the caller commits.

    An imported version whose geometry this Model already owns maps onto the
    existing version. Any other version is created with the parents that map;
    ancestry is never invented, so a version whose parents are all unknown
    here becomes another root of the history. The active version is set only
    on a Model that has none yet: importing never switches what the library
    shows for an existing Model.
    """
    assert model.id is not None
    model_id = model.id
    _lock_model(session, model_id)
    mapped: dict[int, int] = {}
    for row in sorted(versions, key=lambda item: item.number):
        existing = _owned_version(session, model_id, row.source_hashes)
        if existing is not None:
            mapped[row.source_id] = existing
            continue
        version = _insert_version(
            session,
            model_id,
            origin=DesignVersionOrigin(row.origin),
            label=row.label,
            notes=row.notes,
            created_by=created_by,
        )
        assert version.id is not None
        if row.archived:
            version.archived_at = utcnow()
            session.add(version)
        position = 0
        for parent in row.parent_source_ids:
            if parent in mapped and mapped[parent] < version.id:
                session.add(
                    DesignVersionParent(
                        model_id=model_id,
                        version_id=version.id,
                        parent_version_id=mapped[parent],
                        position=position,
                    )
                )
                position += 1
        for digest in row.source_hashes:
            digest = digest.lower()
            owner = session.get(DesignSourceHash, digest)
            if owner is None:
                session.add(
                    DesignSourceHash(
                        sha256=digest, model_id=model_id, design_version_id=version.id
                    )
                )
            elif owner.model_id == model_id and owner.design_version_id is None:
                owner.design_version_id = version.id
                session.add(owner)
        mapped[row.source_id] = version.id
        session.flush()
    if model.active_design_version_id is None and mapped:
        chosen = mapped.get(active_source_id) if active_source_id is not None else None
        active = session.get(
            DesignVersion, chosen if chosen is not None else min(mapped.values())
        )
        assert active is not None
        _point_active(session, model, active)
    return mapped


def _owned_version(session: Session, model_id: int, digests: list[str]) -> int | None:
    for digest in digests:
        owner = session.get(DesignSourceHash, digest.lower())
        if (
            owner is not None
            and owner.model_id == model_id
            and owner.design_version_id is not None
        ):
            return owner.design_version_id
    return None
