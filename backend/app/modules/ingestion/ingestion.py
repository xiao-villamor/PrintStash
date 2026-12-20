"""Artifact commit: staged bytes become a durable, deduplicated Artifact.

This is the whole hot path of ingestion. Hash, dedupe, resolve the Model,
publish the blob and commit the File row with an empty ``metadata`` row, then
nudge the derivative sources. Nothing here parses G-code, renders a mesh or
extracts a thumbnail: those are derivatives, computed by their own jobs from
the committed bytes, so an upload is durable as soon as its bytes are.
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache, wraps
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Concatenate,
    Optional,
    ParamSpec,
    TypeVar,
)

from sqlalchemy import BigInteger, String, bindparam, case, cast, exists, func, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.cancellation import OperationCancelled, checkpoint
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    ArchiveMember,
    ArtifactMaterialRequirement,
    Collection,
    CollectionRole,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
    FileRevisionStatus,
    FileType,
    InboxItemResult,
    LibrarySourceKind,
    Metadata,
    Model,
    ModelTagLink,
    OwnedStorageObject,
    StorageObjectState,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.db.text_bounds import column_length, fits
from app.modules.identity import rbac
from app.modules.library import taxonomy
from app.modules.library.design_versions import (
    DesignTarget,
    ExistingDesign,
    NewDesign,
    SourceDesign,
    model_for_source,
    place_artifact,
    record_model_source,
)
from app.modules.library.volume_metadata import apply_volume, incoming_volume
from app.modules.storage import storage
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StagedRemoteObject,
    StorageBackend,
    StorageCollisionError,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import (
    abandon_publication,
    finish_publication_batch,
    prepare_file,
    provider_ref_for_backend,
)
from app.modules.storage.storage_publication import PendingPublication
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

if TYPE_CHECKING:
    from printstash_core.mesh.measurements import VolumeMeasurement

    from app.modules.ingestion.batch_contracts import BatchCommitReference
    from app.modules.library.provenance import ProvenanceContext
    from app.modules.storage.capacity import CapacityReservationHandle

logger = get_logger(__name__)


ProgressFn = Callable[[str], None]
_P = ParamSpec("_P")
_R = TypeVar("_R")

# SQLite deployments are intentionally single-process, but background tasks
# can persist two Artifacts concurrently in different worker threads. Striped
# locks avoid an unbounded per-Model lock registry while keeping unrelated
# Models concurrent. The database counter below remains the cross-process/
# Postgres source of truth.
_ARTIFACT_LOCKS = tuple(threading.RLock() for _ in range(256))


class ArtifactDurabilityError(RuntimeError):
    """A committed artifact cannot be used from a fresh session/storage view."""


class ArtifactCommitUncertain(RuntimeError):
    """The domain commit outcome is unknown; storage evidence was preserved."""


def _fault_injection_checkpoint(_stage: str, _job_id: str) -> None:
    """Stable monkeypatch seam for commit-boundary regression tests."""


def _resolve_committed_artifact(
    *,
    backend,
    key: str,
    model_id: int,
    blob_hash: str,
    ingestion_key: str | None,
) -> File | None:
    """Resolve a commit acknowledgement failure without touching the blob."""
    with get_session_factory().session() as verification:
        namespace = backend.namespace_for(key)
        provider_ref = provider_ref_for_backend(backend, namespace=namespace)
        provider_scope = OwnedStorageObject.provider_ref == provider_ref
        # Local receipts written before provider_ref was introduced are safe
        # to resolve only within the current backend namespace. Remote legacy
        # NULL receipts intentionally have no compatibility path: their
        # destination cannot be proven and destructive recovery must fail
        # closed.
        if backend.backend_name == "local":
            provider_scope = provider_scope | OwnedStorageObject.provider_ref.is_(None)  # type: ignore[union-attr]
        ownership = verification.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.backend == backend.backend_name,
                OwnedStorageObject.namespace == namespace,
                provider_scope,
                OwnedStorageObject.key == key,
                OwnedStorageObject.state == StorageObjectState.COMMITTED,
            )
        ).first()
        if ownership is None:
            return None
        statement = select(File).where(
            File.model_id == model_id,
            File.path == key,
            File.sha256 == blob_hash,
        )
        if ingestion_key is not None:
            statement = statement.where(File.ingestion_key == ingestion_key)
        candidate = verification.exec(statement).first()
        if candidate is None:
            return None
        # Return a detached copy; the caller's failed transaction must not be
        # reused after the acknowledgement boundary.
        verification.expunge(candidate)
        return candidate


def _attach_ingested_artifact(
    session: Session, file_row: File, context: ProvenanceContext
):
    """Attach provenance without taking over artifact transaction ownership.

    The import is deliberately deferred so all existing ingestion callers stay
    independent of the optional capture/provenance feature until they pass a
    context.  The provenance service must not commit here: this caller owns the
    File, metadata, storage receipts, and their rollback as one transaction.
    """
    from app.modules.library.provenance import attach_ingested_artifact

    return attach_ingested_artifact(session, file_row, context).storage_retirements


def verify_durable_artifact(
    session_factory: SessionFactory,
    *,
    model_id: int,
    file_id: int,
) -> None:
    """Verify rows and the blob from a new transaction before publishing terminal."""
    with session_factory.scoped_session() as verification_session:
        # Check the committed relationship in one snapshot. This proves
        # persistence even if the Model has since moved to the trash.
        publication = verification_session.exec(
            select(File.path, File.is_external)
            .join(Model, col(Model.id) == col(File.model_id))
            .join(Metadata, col(Metadata.file_id) == col(File.id))
            .where(File.id == file_id, Model.id == model_id)
        ).one_or_none()
        if publication is None:
            raise ArtifactDurabilityError("artifact_rows_not_durable")
        primary_key, external = publication

    if external:
        # A linked NAS Artifact is owned by its library, not the vault backend,
        # so only its row is ours to verify.
        return
    if not get_backend().exists(primary_key):
        raise ArtifactDurabilityError("artifact_blob_not_durable")


@lru_cache(maxsize=1)
def _occupied_slug_run():
    """Count consecutive occupied slots with an indexed lookup per candidate.

    The base is slot 1. Each matching row advances the search by one and the
    first gap stops it. A prefix scan would also read unrelated names such as
    base-plate and materialize the whole family in Python. Cache only the SQL.
    """
    occupied = (
        select(cast(bindparam("first_slot"), BigInteger).label("slot"))
        .select_from(Model)
        .where(Model.slug == bindparam("first_slug"))
        .cte("occupied", recursive=True)
    )
    following = occupied.c.slot + 1
    candidate = bindparam("prefix", type_=String) + cast(following, String)
    occupied = occupied.union_all(
        select(following)
        .select_from(occupied)
        .join(Model, col(Model.slug) == candidate)
    )
    return select(func.count()).select_from(occupied)


def unique_model_slug(session: Session, name: str) -> str:
    """Find the first free Model slug, including names reserved by trash."""
    limit = column_length(Model.slug)
    base = storage.slugify(name)
    first = 1
    while True:
        # The prefix stays the same until another suffix digit forces a
        # shorter base. At that boundary resume with the new bounded prefix.
        prefix = storage.bounded_slug(base, limit - len(str(first)) - 1) + "-"
        digits = limit - len(prefix)
        initial = (
            storage.bounded_slug(base, limit) if first == 1 else f"{prefix}{first}"
        )
        count = session.exec(
            _occupied_slug_run(),
            params={"first_slot": first, "first_slug": initial, "prefix": prefix},
        ).one()
        if not count:
            return initial
        free = first + count
        if len(str(free)) <= digits:
            return f"{prefix}{free}"
        first = 10**digits


def checked_model_name(name: str) -> str:
    """Return *name* when the Model name column holds it."""
    if not fits(Model.name, name):
        raise OperationError("model_name_too_long")
    return name


def _reserve_next_version(session: Session, model_id: int) -> int:
    """Atomically reserve and return one Artifact version for a Model.

    Updating the owner row serializes callers on both SQLite and Postgres. The
    increment lives in the same transaction as the File row, so a failed
    persistence rolls the reservation back together with the row.
    """
    # Self-heal counters for rows created by older integrations/tests that may
    # have inserted File rows directly. The migration backfills production
    # data, while this floor keeps the invariant true for future raw imports.
    minimum_next = (
        select(func.coalesce(func.max(File.version) + 1, 1))
        .where(File.model_id == model_id)
        .scalar_subquery()
    )
    reserved = case(
        (Model.next_file_version < minimum_next, minimum_next),
        else_=Model.next_file_version,
    )
    statement = (
        update(Model)  # pyright: ignore[reportCallIssue]
        .where(Model.id == model_id)  # pyright: ignore[reportArgumentType]
        .values(next_file_version=reserved + 1)
        .returning(Model.next_file_version)  # pyright: ignore[reportArgumentType]
    )
    next_value = session.execute(statement).scalar_one_or_none()
    if next_value is None:
        raise RuntimeError("artifact_model_not_found")
    return int(next_value) - 1


def _reserve_version_before_publication(session: Session, model: Model) -> int:
    """Durably allocate the logical version before storage publication.

    The short independent transaction avoids holding SQLite's caller write lock
    while the ownership ledger reserves its storage key. A failed publication
    may leave a harmless version gap; no File row can observe a duplicate.
    """
    assert model.id is not None
    with Session(bind=session.get_bind(), expire_on_commit=False) as reservation:
        version = _reserve_next_version(reservation, model.id)
        reservation.commit()
    session.expire(model, ["next_file_version"])
    return version


def _available_vault_key(backend, *, slug: str, version: int, filename: str) -> str:
    """Create an opaque backend-owned key for a new Artifact.

    ``slug`` and ``version`` remain in the signature while legacy callers are
    migrated, but neither user labels nor manifest values participate in new
    physical destinations.
    """
    del slug, version
    suffix = Path(storage.validate_leaf_name(filename)).suffix.lower()
    return backend.blob_key("_objects", 0, f"{uuid.uuid4().hex}{suffix}")


def _resolved_once(session: Session, path: str) -> Callable[[], Collection | None]:
    """Resolve ``path`` on first use only: creating a Model and attaching its
    taxonomy both ask for the same Collection in one commit."""
    resolved: list[Collection | None] = []

    def resolve() -> Collection | None:
        if not resolved:
            resolved.append(taxonomy.resolve_or_create_collection(session, path))
        return resolved[0]

    return resolve


def _apply_taxonomy(
    session: Session,
    model: Model,
    collection: Callable[[], Collection | None] | None,
    tags_raw: Optional[str],
    *,
    overwrite_collection: bool = False,
) -> None:
    """Resolve & attach collection + tags. Idempotent.

    ``collection`` resolves the requested Collection; a Model that is already
    there is neither rewritten nor re-announced.
    """
    if collection is not None:
        cat = collection()
        if cat is not None and model.collection_id != cat.id:
            if overwrite_collection or model.collection_id is None:
                model.collection_id = cat.id
                session.add(model)
                content_changed(session, "model", [model.id])
                session.commit()

    tag_names = taxonomy.parse_tag_input(tags_raw)
    if tag_names:
        new_tags = taxonomy.resolve_or_create_tags(session, tag_names)
        existing_ids = {
            row.tag_id
            for row in session.exec(
                select(ModelTagLink).where(ModelTagLink.model_id == model.id)
            ).all()
        }
        for tag in new_tags:
            if tag.id not in existing_ids:
                session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
        session.add(model)
        content_changed(session, "model", [model.id])
        session.commit()


def resolve_or_create_model(
    session: Session,
    *,
    dedup_hash: str,
    model_name: str,
    source_url: str | None = None,
    actor: User | None = None,
    collection: Callable[[], Collection | None] | None = None,
) -> tuple[Model, bool]:
    """Look up a Model by content hash, creating one when absent.

    Returns ``(model, created)``. On a dedup hit the model is un-trashed and,
    when *actor* is supplied, the caller's EDIT permission on its collection is
    enforced (system callers such as the library scanner pass ``actor=None``).
    Shared by the upload pipeline and the external-library scan engine so both
    agree on model identity.

    ``collection`` names the Collection a new Model is created in; it is asked
    only when one is created. A Model moved into its Collection after it was
    created changes who may see it: it is briefly visible at the root, and
    every open library view must assume its access changed and start over.
    """
    existing = model_for_source(session, dedup_hash)
    if existing is None:
        name = checked_model_name(model_name)
        home = collection() if collection is not None else None
        slug = unique_model_slug(session, name)
        model = Model(
            name=name,
            slug=slug,
            hash=dedup_hash,
            source_url=source_url,
            collection_id=None if home is None else home.id,
        )
        session.add(model)
        try:
            session.flush()
            # The source identity commits with the Model: no other writer can
            # see the Model without knowing which bytes it was created from.
            record_model_source(session, model)
            content_changed(session, "model", (row.id for row in (model,)))
            session.commit()
        except IntegrityError:
            # Another upload of the same bytes won the race between the SELECT
            # above and this INSERT (Model.hash and the identity are unique).
            # Dedup onto theirs rather than failing the second uploader's
            # request.
            session.rollback()
            existing = model_for_source(session, dedup_hash)
            if existing is None:
                raise
        else:
            session.refresh(model)
            return model, True

    if actor is not None:
        rbac.require_model_collection_role(
            session, actor, existing.collection_id, CollectionRole.EDIT
        )
    if existing.purge_token is not None:
        raise RuntimeError("resource_purge_in_progress")
    existing.deleted_at = None
    existing.deleted_by = None
    existing.updated_at = utcnow()
    session.add(existing)
    content_changed(session, "model", [existing.id])
    session.commit()
    session.refresh(existing)
    return existing, False


@dataclass(frozen=True)
class VaultDestination:
    """The vault's own store, at a key the backend chooses."""


@dataclass(frozen=True)
class ExternalWriteback:
    """A new file moved onto a mounted external library's root.

    ``path`` is the caller's collision-safe destination under that root.
    """

    path: str
    library_id: int
    source_mtime: float | None = None


@dataclass(frozen=True)
class ExternalIndexed:
    """A file already in an external library, indexed where it lies.

    Nothing is moved: ``path`` is where the library keeps it (a NAS path or a
    remote source's URI), and the staged path is only read for its size.
    """

    path: str
    library_id: int
    # Where the library knows the file: a path relative to its root, or a
    # remote source's key. Written with the row, so indexing one file is one
    # commit rather than an insert and a follow-up update.
    source_key: str
    verified_at: datetime
    source_mtime: float | None = None
    source_etag: str | None = None
    source_version_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class ExternalArchived(ExternalIndexed):
    """A model file inside an archive of an external library, indexed in place.

    ``path`` and ``source_key`` name it with each archive as a folder. The
    member is never extracted to be indexed: the scan streamed it through its
    digest, so ``size`` is given here and the command's staged path is not
    read. The Artifact's ``ArchiveMember`` row commits with it.
    """

    size: int
    archive_key: str
    chain: tuple[str, ...]
    archive_size: int
    archive_mtime: float | None = None
    archive_etag: str | None = None


Destination = VaultDestination | ExternalWriteback | ExternalIndexed


@dataclass(frozen=True)
class Revision:
    """What the user said about a G-code revision when adding it."""

    label: str | None = None
    status: FileRevisionStatus | None = None
    notes: str | None = None
    is_recommended: bool = False
    # A Model's first live G-code claims the recommendation marker unless the
    # caller manages recommendation itself.
    auto_recommend_first_gcode: bool = True


@dataclass(frozen=True)
class ArtifactCommand:
    """One Artifact to persist onto ``model``: everything the caller decided.

    ``meta`` carries facts the caller already has (a portable library import);
    otherwise the Metadata row starts empty, every value unknown, and the
    derivative Jobs fill it. ``staged_origin`` identifies the verified bytes
    already in the vault's store, allowing publication by server-side copy
    instead of re-upload.
    """

    model: Model
    staged_path: Path
    original_filename: str
    file_type: FileType
    blob_hash: str
    # The Design Version the Artifact joins; resolved in the recording
    # transaction, so a new version never exists without its primary file.
    design: DesignTarget
    destination: Destination = VaultDestination()
    revision: Revision = Revision()
    meta: dict[str, Any] | None = None
    ingestion_key: str | None = None
    provenance_context: ProvenanceContext | None = None
    staged_origin: StagedRemoteObject | None = None
    batch_commit: BatchCommitReference | None = None
    on_reserved: Callable[[], None] | None = None


@dataclass(frozen=True)
class _Reserved:
    """What is claimed before any byte moves: a version, a key, the space."""

    version: int
    key: str
    capacity: CapacityReservationHandle | None


@dataclass(frozen=True)
class _Published:
    """Where the bytes ended up, and the evidence the row commit adopts."""

    size_bytes: int
    source_mtime: float | None
    receipt: CreationReceipt | None
    # Vault bytes carry a pending ownership publication; linked NAS bytes stay
    # user-owned and carry none.
    publication: PendingPublication | None


def _serialize_artifact_persistence(
    func: Callable[Concatenate[Session, ArtifactCommand, _P], _R],
) -> Callable[Concatenate[Session, ArtifactCommand, _P], _R]:
    @wraps(func)
    def serialized(
        session: Session, command: ArtifactCommand, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        if command.model.id is None:
            raise RuntimeError("artifact_model_not_persisted")
        lock = _ARTIFACT_LOCKS[command.model.id % len(_ARTIFACT_LOCKS)]
        with lock:
            return func(session, command, *args, **kwargs)

    return serialized


def _bound_library(
    session: Session, destination: Destination
) -> ExternalLibrary | None:
    """The external library a destination writes into, proven still bound.

    External roots are independently owned from the active vault backend.
    A write-back revalidates the durable marker before reserving a version or
    publishing bytes so a remount/replacement cannot receive a write. Indexing
    in place writes nothing into the source: its scan pins the root itself.
    """
    if isinstance(destination, VaultDestination):
        return None
    from app.modules.sources.root_binding import (
        ExternalRootBindingError,
        assert_root_binding,
    )

    library = session.get(ExternalLibrary, destination.library_id)
    if library is None:
        raise ExternalRootBindingError("unbound", "external_library_missing")
    if isinstance(destination, ExternalWriteback):
        if library.source_kind != LibrarySourceKind.MOUNTED:
            # Remote sources are intentionally read-only. A future writeback
            # capability must prove atomic create/replace per protocol before
            # it can cross this boundary.
            raise ExternalRootBindingError("read_only", "remote_writeback_disabled")
        assert_root_binding(library)
    elif library.writeback_enabled:
        assert_root_binding(library)
    return library


def _mtime(path: str) -> float | None:
    """The modification time of an external file, when its path can be read."""
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def _reserve(
    session: Session,
    command: ArtifactCommand,
    backend: StorageBackend,
    session_factory: SessionFactory | None,
) -> _Reserved:
    """Claim the version, the storage key and the space; no byte moves yet."""
    from app.modules.storage.capacity import CapacityManager, CapacityResource
    from app.modules.storage.capacity_estimates import vault_allocation

    model = command.model
    assert model.id is not None
    destination = command.destination
    if isinstance(destination, ExternalIndexed):
        # Indexed in place: no bytes move, so there is no publication to keep
        # the writer free for. The version rides the transaction that records
        # the row, and a row that fails to record consumes none. A scan pays
        # one write transaction per file instead of two.
        version = _reserve_next_version(session, model.id)
        session.expire(model, ["next_file_version"])
    else:
        version = _reserve_version_before_publication(session, model)
    key = (
        _available_vault_key(
            backend,
            slug=model.slug,
            version=version,
            filename=command.original_filename,
        )
        if isinstance(destination, VaultDestination)
        else destination.path
    )
    capacity = None
    if not isinstance(destination, ExternalIndexed):
        size = command.staged_path.stat().st_size
        allocation = (
            CapacityResource.for_path(Path(key), size, role="external writeback")
            if isinstance(destination, ExternalWriteback)
            else vault_allocation(size)
        )
        capacity = CapacityManager(session_factory or get_session_factory()).reserve(
            f"artifact:{model.id}:{version}", [allocation], transient=True
        )
    return _Reserved(version, key, capacity)


def _publish(
    session: Session,
    command: ArtifactCommand,
    reserved: _Reserved,
    backend: StorageBackend,
    library: ExternalLibrary | None,
) -> _Published:
    """Put the bytes where the Artifact will point; no row is written yet.

    No transaction of the caller's is open while bytes move: the ownership
    ledger records its reservation and receipt in short transactions of its
    own, and the row commit that follows only adopts them.
    """
    destination = command.destination
    if isinstance(destination, ExternalIndexed):
        # An external Artifact is indexed in place. Its opaque ``path`` is a
        # NAS path, not a key in the active vault backend (which may be
        # S3/WebDAV), so never ask that backend to stat it.
        return _Published(
            destination.size
            if isinstance(destination, ExternalArchived)
            else command.staged_path.stat().st_size,
            destination.source_mtime
            if destination.source_mtime is not None
            else _mtime(reserved.key),
            None,
            None,
        )
    if isinstance(destination, ExternalWriteback):
        # A NAS path is independent of the active vault backend. Bind a local
        # adapter to this library root so its ownership proof cannot be
        # interpreted as an S3/WebDAV key.
        from app.modules.sources.root_binding import expected_root_marker

        if library is None:
            raise RuntimeError("external_library_missing")
        library_root = Path(library.root_path).expanduser().resolve(strict=False)
        external_backend = LocalStorageBackend(
            external_roots=(library_root,),
            external_root_bindings={library_root: expected_root_marker(library)},
        )
        # ``move_in`` performs the only authoritative collision check using
        # the backend's atomic create-only primitive. Linked NAS bytes remain
        # user-owned: publish add-only and do not create a vault
        # ownership-ledger row or delete intent.
        receipt = external_backend.move_in(command.staged_path, reserved.key)
        # Capture the on-disk mtime of the file just written so the next scan
        # recognises it as unchanged (no re-import).
        return _Published(
            receipt.size,
            destination.source_mtime
            if destination.source_mtime is not None
            else _mtime(reserved.key),
            receipt,
            None,
        )
    publication = prepare_file(
        session,
        backend,
        reserved.key,
        command.staged_path,
        object_kind="artifact",
        sha256=command.blob_hash,
        move=True,
        remote_source=command.staged_origin,
    )
    return _Published(publication.receipt.size, None, publication.receipt, publication)


def _record(
    session: Session,
    command: ArtifactCommand,
    reserved: _Reserved,
    published: _Published,
    volume: VolumeMeasurement,
) -> File:
    """Stage the File, its Metadata and what adopts the bytes; caller commits.

    One transaction for the whole Artifact: a File row committed without its
    Metadata row would have no row for the derivatives to fill.
    """
    from app.modules.derivatives.jobs import nudge_with_commit

    model_id = command.model.id
    assert model_id is not None
    destination = command.destination
    external = not isinstance(destination, VaultDestination)
    revision = command.revision
    is_recommended = revision.is_recommended
    design_version = place_artifact(
        session, model_id, command.design, command.file_type
    )
    assert design_version.id is not None
    if command.file_type == FileType.GCODE:
        # A recommendation is scoped to one Design Version: each version keeps
        # its own known-good Revision and none borrows another version's.
        recommended_rows = session.exec(
            select(File).where(
                File.design_version_id == design_version.id,
                File.file_type == FileType.GCODE,
                File.is_recommended == True,  # noqa: E712
                live(File),
            )
        ).all()
        if is_recommended:
            # Clear first and flush before inserting the replacement so the
            # partial unique index is never transiently violated.
            for recommended in recommended_rows:
                recommended.is_recommended = False
                session.add(recommended)
            if recommended_rows:
                session.flush()
        else:
            # A version's first live G-code claims the recommendation marker.
            is_recommended = (
                revision.auto_recommend_first_gcode and not recommended_rows
            )

    file_row = File(
        model_id=model_id,
        design_version_id=design_version.id,
        path=reserved.key,
        original_filename=command.original_filename,
        file_type=command.file_type,
        version=reserved.version,
        size_bytes=published.size_bytes,
        sha256=command.blob_hash,
        revision_label=revision.label,
        revision_status=revision.status,
        revision_notes=revision.notes,
        is_recommended=is_recommended,
        is_external=external,
        external_library_id=None
        if isinstance(destination, VaultDestination)
        else destination.library_id,
        source_mtime=published.source_mtime,
        ingestion_key=command.ingestion_key,
    )
    if isinstance(destination, ExternalIndexed):
        file_row.source_key = destination.source_key
        file_row.source_etag = destination.source_etag
        file_row.source_version_id = destination.source_version_id
        file_row.source_verified_at = destination.verified_at
    # flush() allocates the id provenance needs without ending the transaction.
    session.add(file_row)
    session.flush()
    assert file_row.id is not None
    if isinstance(destination, ExternalArchived):
        session.add(
            ArchiveMember(
                file_id=file_row.id,
                library_id=destination.library_id,
                archive_key=destination.archive_key,
                chain=list(destination.chain),
                archive_size=destination.archive_size,
                archive_mtime=destination.archive_mtime,
                archive_etag=destination.archive_etag,
            )
        )
    retirements: tuple[Any, ...] = ()
    if command.provenance_context is not None:
        # The File id exists, but the Artifact has not yet become visible.
        # A provenance failure therefore follows the established rollback
        # path for both its link and the bytes/row it describes.
        retirements = _attach_ingested_artifact(
            session, file_row, command.provenance_context
        )
    # A caller's facts may carry detection-only keys (e.g.
    # printer_preset_name) that have no Metadata column.
    meta = command.meta or {}
    md_fields = {
        k: v
        for k, v in meta.items()
        if k in Metadata.model_fields and k not in {"id", "file_id", "created_at"}
    }
    metadata = Metadata(file_id=file_row.id, **md_fields)
    apply_volume(metadata, volume)
    session.add(metadata)
    requirements = meta.get("material_requirements")
    if isinstance(requirements, list):
        for requirement in requirements:
            if not isinstance(requirement, dict):
                continue
            material_type = requirement.get("material_type")
            if not isinstance(material_type, str) or not material_type.strip():
                continue
            session.add(
                ArtifactMaterialRequirement(
                    file_id=file_row.id,
                    tool_index=int(requirement.get("tool_index") or 0),
                    material_type=material_type.strip(),
                    color_hex=requirement.get("color_hex"),
                )
            )
    content_changed(session, "model", [model_id])
    if command.batch_commit is not None:
        from .batch_store import record_committed

        record_committed(session, command.batch_commit, file_row, deduplicated=False)
    session.flush()
    finish_publication_batch(
        session,
        publications=(published.publication,)
        if published.publication is not None
        else (),
        retirements=retirements,
    )
    # Derivatives are not part of the File+Metadata integrity boundary. The
    # sources find this Artifact by themselves; the nudge only makes that
    # happen now rather than at the next tick, and its dirty marks ride on
    # this commit instead of taking the writer again after it.
    nudge_with_commit(
        session,
        file_row,
        project_absence=command.batch_commit.project_absence
        if command.batch_commit is not None
        else None,
    )
    return file_row


@_serialize_artifact_persistence
def persist_artifact(
    session: Session,
    command: ArtifactCommand,
    *,
    session_factory: SessionFactory | None = None,
) -> File:
    """Persist a staged Artifact onto its Model: the only Artifact-persistence path.

    Three steps, each with one job. ``_reserve`` claims the version, the key
    and the space. ``_publish`` puts the bytes there with no transaction of
    this session open. ``_record`` writes the File and its Metadata and adopts
    the bytes, in the one transaction this function commits. After the commit
    the derivative sources find the Artifact by themselves.

    The destination decides what moves: the vault's store, a file written back
    into a mounted external library, or a file indexed where it already lies.
    """
    from app.modules.derivatives.jobs import nudge_for
    from app.modules.media.sliced_gcode import is_sliced_filename

    if is_sliced_filename(command.original_filename):
        command = replace(command, file_type=FileType.GCODE)

    model_id = command.model.id
    assert model_id is not None
    # A caller's volume evidence is refused before anything is reserved or moved.
    volume = incoming_volume(command.meta, command.file_type)
    backend = get_backend()
    library = _bound_library(session, command.destination)

    if command.ingestion_key is not None:
        existing_ingestion = session.exec(
            select(File).where(File.ingestion_key == command.ingestion_key)
        ).first()
        if existing_ingestion is not None:
            return existing_ingestion

    # Callers hand this service transaction ownership and it commits on
    # success. End any read-only transaction used to load the Model before the
    # counter UPDATE so SQLite never has to upgrade a stale read transaction
    # while another process owns the write lock.
    session.commit()
    reserved = _reserve(session, command, backend, session_factory)
    published: _Published | None = None
    commit_started = False
    commit_resolved = False
    try:
        # A speculative scratch allocation must never displace this
        # Artifact's destination claim. The writer is free at this point.
        if command.on_reserved is not None:
            command.on_reserved()
            # Opening the next window can block on storage. A withdrawal
            # during that wait must precede even an add-only NAS write.
            checkpoint(force=True)
        published = _publish(session, command, reserved, backend, library)
        file_row = _record(session, command, reserved, published, volume)
        # A driver may acknowledge a committed transaction as an exception
        # (for example, a connection loss after COMMIT). From here onward the
        # blob must be preserved until a fresh session resolves the outcome.
        commit_started = True
        session.commit()
    except BaseException as exc:
        session.rollback()
        if commit_started and isinstance(exc, OperationCancelled):
            # A cooperative stop cannot determine whether COMMIT was acknowledged.
            # Keep authoritative bytes and ownership; retry finds any committed File.
            raise
        publication = published.publication if published is not None else None
        if commit_started and publication is not None:
            key = publication.receipt.key
            try:
                resolved = _resolve_committed_artifact(
                    backend=backend,
                    key=key,
                    model_id=model_id,
                    blob_hash=command.blob_hash,
                    ingestion_key=command.ingestion_key,
                )
            except Exception as resolution_exc:
                # The acknowledgement and the verification query are separate
                # failure domains. If the latter is unavailable, the outcome is
                # still unknown and the committed bytes must remain retryable.
                raise ArtifactCommitUncertain(
                    f"artifact commit outcome unknown for {key}"
                ) from resolution_exc
            if resolved is None:
                # Unknown commit state is retryable and reconciled by the
                # ownership worker. Deleting here could destroy a committed
                # artifact when only the acknowledgement was lost.
                raise ArtifactCommitUncertain(
                    f"artifact commit outcome unknown for {key}"
                ) from exc
            file_row = resolved
            commit_resolved = True
        else:
            # Before the domain commit boundary, exact receipt rollback is safe.
            # External-library bytes remain user-owned for the next scan.
            if publication is not None:
                try:
                    if abandon_publication(session, publication):
                        backend.rollback_create(publication.receipt)
                except Exception as cleanup_exc:
                    # SQL retirement and physical rollback are both best effort;
                    # retain the durable receipt if either cannot prove cleanup.
                    exc.add_note(f"receipt cleanup failed: {cleanup_exc}")
            raise
    finally:
        if reserved.capacity is not None:
            reserved.capacity.release()

    if commit_resolved:
        # The acknowledgement was lost, and with it the nudge that commit
        # carried: the resolved row is detached, so nudge from the caller's
        # database without refreshing it.
        nudge_for(session, file_row)
        return file_row
    session.refresh(file_row)
    return file_row


@dataclass
class WriteTarget:
    """Resolved destination for a blob about to be persisted.

    ``dest_key=None`` means the default vault location (``blob_key``); a non-None
    value is an absolute path under a NAS library root (write-back).
    """

    dest_key: str | None
    is_external: bool
    external_library_id: int | None
    source_mtime: float | None

    def destination(self) -> Destination:
        """Where ``persist_artifact`` writes for this target."""
        if not self.is_external:
            return VaultDestination()
        if self.dest_key is None or self.external_library_id is None:
            raise RuntimeError("external_write_target_incomplete")
        return ExternalWriteback(
            self.dest_key, self.external_library_id, self.source_mtime
        )


def _collision_safe_path(directory: Path, filename: str) -> Path:
    """Return a path in *directory* for *filename* that does not clobber an
    existing file (append -2, -3, ...). We never overwrite bytes on the NAS."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = Path(filename).stem, Path(filename).suffix
    n = 2
    while True:
        candidate = directory / f"{stem}-{n}{suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def resolve_write_target(
    session: Session,
    *,
    model: Model,
    original_filename: str,
    collection: Optional[str],
    target_library_id: int | None,
) -> WriteTarget:
    """Decide whether a new blob is written back into a NAS library or vault.

    Rules: a model that already has external (source-linked) files keeps new
    files/revisions in that same library when write-back is on for it
    (write-back follows the model); when that source is read-only (every
    remote source, and a mounted one without write-back) they go to the
    vault. A brand-new model uses the upload's chosen ``target_library_id``,
    which must be a source with write-back on; otherwise the blob goes to
    vault storage. When the feature is disabled everything is vault.
    """
    from app.modules.administration.runtime_config import external_libraries_enabled
    from app.modules.sources.root_binding import (
        ExternalRootBindingError,
        assert_root_binding,
    )

    vault = WriteTarget(None, False, None, None)
    # The external-library toggle is a deployment-wide policy switch.  Keep
    # the historical vault behavior while it is off, including when callers
    # still send a stale/explicit target_library_id from an older client.
    if not external_libraries_enabled(session):
        return vault

    library_id: int | None = None
    archived = exists().where(col(ArchiveMember.file_id) == col(File.id))
    existing_ext = session.exec(
        select(File).where(
            File.model_id == model.id,
            File.is_external == True,  # noqa: E712
            live(File),
            ~archived,
        )
    ).first()
    if existing_ext is not None and existing_ext.external_library_id is not None:
        library_id = existing_ext.external_library_id
    elif session.exec(
        select(File.id).where(File.model_id == model.id, live(File), archived)
    ).first():
        # A Model found inside a source's archive keeps that archive as it
        # is: what is added to it lives in the vault.
        return vault
    elif target_library_id is not None:
        library_id = target_library_id

    if library_id is None:
        return vault

    library = session.get(ExternalLibrary, library_id)
    if library is None:
        raise ExternalRootBindingError("missing", "external_library_missing")

    if not library.writeback_enabled:
        if existing_ext is not None:
            # A read-only source keeps the files it indexed; what is added to
            # its Models lives in the vault.
            return vault
        # An explicit destination that cannot be written is refused rather
        # than silently stored somewhere the caller did not choose.
        raise ExternalRootBindingError("read_only", "library_source_read_only")

    # An explicitly selected library, or a model already linked to one, must
    # fail closed. Falling back to vault storage would make the UI appear to
    # succeed while silently breaking the external mirror contract.
    assert_root_binding(library)
    # Store and derive destinations from one canonical root.  This keeps scan
    # paths, collection mapping, and write-back keys identical even when an
    # operator configured the library through a symlink or relative path.
    root = Path(library.root_path).expanduser().resolve(strict=False)
    segments: list[str] = []
    if (
        library.collection_mode == ExternalLibraryCollectionMode.MIRROR
        and model.collection_id is not None
    ):
        coll = session.get(Collection, model.collection_id)
        if coll is not None:
            seen: set[int] = set()
            while coll is not None:
                if (
                    coll.id is None
                    or coll.id in seen
                    or coll.name in {"", ".", ".."}
                    or "/" in coll.name
                    or "\\" in coll.name
                ):
                    raise StorageCollisionError(
                        "external_library_invalid_collection_path"
                    )
                seen.add(coll.id)
                segments.append(coll.name)
                coll = (
                    session.get(Collection, coll.parent_id) if coll.parent_id else None
                )
    dest_dir = root.joinpath(*reversed(segments))
    dest_path = _collision_safe_path(dest_dir, original_filename)
    try:
        canonical_root = root.resolve(strict=True)
        canonical_target = dest_path.resolve(strict=False)
        canonical_target.relative_to(canonical_root)
    except (OSError, RuntimeError, ValueError) as exc:
        # A mirrored collection may have been replaced by a symlink since the
        # library was configured. Never follow it outside the declared NAS
        # boundary. The final create remains atomic/no-replace for collision
        # safety after this topology check.
        raise StorageCollisionError("external_library_symlink_escape") from exc
    # Directory creation is deliberately deferred to LocalStorageBackend's
    # descriptor-pinned publication primitive.  Calling Path.mkdir here would
    # recreate a missing mount (or create descendants through a replacement
    # pathname) after the binding check above.
    return WriteTarget(str(canonical_target), True, library_id, None)


@dataclass(frozen=True)
class StagedArtifact:
    """Everything the commit needs about one staged file, from its intent row."""

    staged_path: Path
    original_filename: str
    model_name: str
    file_type: FileType
    collection: Optional[str] = None
    tags: Optional[str] = None
    source_hash: Optional[str] = None
    source_url: Optional[str] = None
    target_library_id: int | None = None
    staged_origin: StagedRemoteObject | None = None
    native_context: dict[str, Any] | None = None
    revision_label: str | None = None
    revision_status: FileRevisionStatus | None = None
    revision_notes: str | None = None
    is_recommended: bool = False
    auto_recommend_first_gcode: bool = True
    # The digest computed while these bytes were received, when the caller has
    # proof the staged file is still that one (``staging_leases.received_digest``).
    # Without it the commit hashes the file.
    received_sha256: str | None = None
    on_reserved: Callable[[], None] | None = None
    # The Design Version a slicer attached the G-code to, when the intake
    # proved which one; otherwise the source identity decides.
    design_version_id: int | None = None


@dataclass(frozen=True)
class CommitOutcome:
    model_id: int
    file_id: int
    created: bool
    deduplicated: bool
    committed_at: datetime
    resumed: bool = False


Report = Callable[..., None]


def _no_report(**_fields: Any) -> None:
    return None


def _model_identity(
    session: Session,
    artifact: StagedArtifact,
    blob_hash: str,
    context: ProvenanceContext | None,
) -> tuple[str, str]:
    """Keep the first committed mesh as the Model identity for this ZIP.

    Inbox acknowledges each member before committing the next one. Its receipts
    survive retries and are scoped to one selection, unlike a publication URL
    which can cover several independent archives. Each File keeps its own hash.
    """
    if artifact.file_type == FileType.GCODE and artifact.source_hash:
        return artifact.source_hash.lower(), artifact.model_name
    if (
        artifact.file_type != FileType.STL
        or context is None
        or context.manifest.source.provider != "printables"
        or context.container_entry_path is None
        or context.inbox_item_id is None
        or context.source_selection_id is None
    ):
        return blob_hash, artifact.model_name
    first = session.exec(
        select(Model.hash)
        .select_from(InboxItemResult)
        .join(File, col(File.id) == col(InboxItemResult.file_id))
        .join(Model, col(Model.id) == col(File.model_id))
        .where(
            InboxItemResult.inbox_item_id == context.inbox_item_id,
            InboxItemResult.source_selection_id == context.source_selection_id,
            InboxItemResult.model_id == File.model_id,
            File.file_type == FileType.STL,
            live(File),
            live(Model),
        )
        .order_by(col(InboxItemResult.id))
        .limit(1)
    ).first()
    title = context.manifest.source.fields.get("title")
    name = title.value.strip() if title else ""
    if not name or not fits(Model.name, name):
        name = artifact.model_name
    return first or blob_hash, name


def commit_staged_artifact(
    artifact: StagedArtifact,
    *,
    ingestion_key: str,
    actor_user_id: int | None = None,
    session_factory: SessionFactory | None = None,
    provenance_context: ProvenanceContext | None = None,
    report: Report = _no_report,
    batch_commit: BatchCommitReference | None = None,
) -> CommitOutcome:
    """Commit one staged file as an Artifact, exactly once per ``ingestion_key``.

    Idempotent across attempts: a retry after the commit finds the Artifact by
    its ingestion key and reports it as resumed instead of creating another.
    Raises on failure; the staged bytes are left for the caller's lease.
    """
    from app.modules.media.sliced_gcode import is_sliced_filename

    if is_sliced_filename(artifact.original_filename):
        artifact = replace(artifact, file_type=FileType.GCODE)
    session_factory = session_factory or get_session_factory()
    with session_factory.scoped_session() as recovery:
        committed = recovery.exec(
            select(File).where(File.ingestion_key == ingestion_key)
        ).first()
        if committed is not None:
            assert committed.id is not None
            if batch_commit is not None:
                from .batch_store import record_committed

                record_committed(recovery, batch_commit, committed, deduplicated=False)
                recovery.commit()
            return CommitOutcome(
                model_id=committed.model_id,
                file_id=committed.id,
                created=False,
                deduplicated=False,
                committed_at=committed.uploaded_at,
                resumed=True,
            )

    if artifact.received_sha256 is not None:
        # Hashed as the bytes arrived, and proven to be the same file since.
        blob_hash = artifact.received_sha256
    else:
        report(stage="hashing", label="hashing", step=1, total_steps=2, progress=0)
        blob_hash = sha256_file(artifact.staged_path, on_chunk=checkpoint)

    if provenance_context is not None:
        provenance_context = replace(provenance_context, blob_sha256=blob_hash)
        from app.modules.library.provenance import (
            attach_existing_artifact,
            preflight_existing_artifact,
        )

        with session_factory.scoped_session() as session:
            preflight = preflight_existing_artifact(session, provenance_context)
        if preflight.status == "reusable":
            assert preflight.model_id is not None and preflight.file_id is not None
            # A byte-level duplicate can still carry a newer source snapshot.
            # Upsert it before returning the existing Artifact; this keeps the
            # dedupe invariant without making capture freshness depend on a
            # new blob write.
            with session_factory.scoped_session() as session:
                existing_file = session.get(File, preflight.file_id)
                if existing_file is None:
                    raise RuntimeError("captured_artifact_missing")
                merged = attach_existing_artifact(
                    session, existing_file, provenance_context
                )
                if batch_commit is not None:
                    from .batch_store import record_committed

                    record_committed(
                        session, batch_commit, existing_file, deduplicated=True
                    )
                session.flush()
                finish_publication_batch(
                    session, publications=(), retirements=merged.storage_retirements
                )
                session.commit()
            return CommitOutcome(
                model_id=preflight.model_id,
                file_id=preflight.file_id,
                created=False,
                deduplicated=True,
                committed_at=utcnow(),
            )
        if preflight.status == "trashed":
            raise RuntimeError("captured_artifact_trashed")

    report(stage="ingesting", label="persisting", step=2, total_steps=2, progress=50)
    with session_factory.scoped_session() as session:
        actor = session.get(User, actor_user_id) if actor_user_id is not None else None
        collection = (
            None
            if not artifact.collection
            else _resolved_once(session, artifact.collection)
        )
        dedup_hash, model_name = _model_identity(
            session, artifact, blob_hash, provenance_context
        )
        model, created = resolve_or_create_model(
            session,
            dedup_hash=dedup_hash,
            model_name=model_name,
            source_url=artifact.source_url,
            actor=actor,
            collection=collection,
        )
        assert model.id is not None
        _apply_taxonomy(session, model, collection, artifact.tags)
        dest = resolve_write_target(
            session,
            model=model,
            original_filename=artifact.original_filename,
            collection=artifact.collection,
            target_library_id=artifact.target_library_id,
        )
        _fault_injection_checkpoint("before_commit", ingestion_key)
        file_row = persist_artifact(
            session,
            ArtifactCommand(
                model=model,
                staged_path=artifact.staged_path,
                original_filename=artifact.original_filename,
                file_type=artifact.file_type,
                blob_hash=blob_hash,
                design=SourceDesign(dedup_hash)
                if artifact.design_version_id is None
                else ExistingDesign(artifact.design_version_id),
                destination=dest.destination(),
                revision=Revision(
                    label=artifact.revision_label,
                    status=artifact.revision_status,
                    notes=artifact.revision_notes,
                    is_recommended=artifact.is_recommended,
                    auto_recommend_first_gcode=artifact.auto_recommend_first_gcode,
                ),
                meta={
                    "native_context_json": json.dumps(
                        artifact.native_context,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                }
                if artifact.native_context is not None
                else None,
                ingestion_key=ingestion_key,
                provenance_context=provenance_context,
                staged_origin=artifact.staged_origin,
                batch_commit=batch_commit,
                on_reserved=artifact.on_reserved,
            ),
            session_factory=session_factory,
        )
        assert file_row.id is not None
        model_id, file_id = model.id, file_row.id
    _fault_injection_checkpoint("after_commit", ingestion_key)
    verify_durable_artifact(session_factory, model_id=model_id, file_id=file_id)
    return CommitOutcome(
        model_id=model_id,
        file_id=file_id,
        created=created,
        deduplicated=False,
        committed_at=utcnow(),
    )


def release_job_staging(job_context: JobContext) -> None:
    """Release exact staging receipts only while this execution remains terminal."""
    from app.modules.work.jobs import jobs

    from .staging_cleanup import release_job

    def release(session: Session, _subject: str) -> None:
        release_job(session, job_context.job_id)

    jobs.reconcile_settled_attempt(
        job_context.job_id,
        job_context.attempt,
        release,
        execution_epoch=job_context.execution_epoch,
    )


def _committed_by_key(
    ingestion_key: str, session_factory: SessionFactory | None
) -> tuple[int, int] | None:
    """The (model, file) an ingestion key already committed, if any."""
    session_factory = session_factory or get_session_factory()
    try:
        with session_factory.scoped_session() as session:
            row = session.exec(
                select(File).where(File.ingestion_key == ingestion_key)
            ).first()
            if row is None or row.id is None:
                return None
            return row.model_id, row.id
    except Exception:  # noqa: BLE001 - an unreadable DB is not proof of a commit
        return None


def ingest_staged_file(
    *,
    job_context: JobContext,
    artifact: StagedArtifact,
    actor_user_id: int | None,
    session_factory: SessionFactory | None = None,
    provenance_context: ProvenanceContext | None = None,
    ingestion_key: str | None = None,
) -> CommitOutcome | None:
    """Commit one staged file on behalf of Job ``job_id`` and settle the Job.

    A committed Artifact settles the Job: the terminal write runs the
    definition's settled cleanup in the same transaction, which is what
    releases the staged bytes' receipt.
    """
    job_id = job_context.job_id

    key = ingestion_key or job_id
    job_context.update(
        current_item=artifact.original_filename,
        total=1,
    )
    try:
        outcome = commit_staged_artifact(
            artifact,
            ingestion_key=key,
            actor_user_id=actor_user_id,
            session_factory=session_factory,
            provenance_context=provenance_context,
            report=job_context.update,
        )
    except Exception as exc:  # noqa: BLE001 - the Job records the failure
        logger.exception("ingestion commit failed", extra={"job_id": job_id})
        committed = _committed_by_key(key, session_factory)
        if committed is None:
            job_context.finish(JobOutcome.FAILED, error=failure_of(exc), retryable=True)
            return None
        # The Artifact is durable even though a later step failed: report what
        # exists rather than a failure the user would retry into a duplicate.
        model_id, file_id = committed
        job_context.settle(
            JobOutcome.COMPLETED,
            completion="partial",
            model_id=model_id,
            file_id=file_id,
            error=failure_of(exc),
            processed=1,
            total=1,
            succeeded=1,
        )
        return None
    _fault_injection_checkpoint("before_terminal", job_id)
    job_context.settle(
        JobOutcome.COMPLETED,
        completion="complete",
        model_id=outcome.model_id,
        file_id=outcome.file_id,
        committed_at=outcome.committed_at,
        processed=1,
        total=1,
        succeeded=1,
        deduplicated=1 if outcome.deduplicated else 0,
        result={
            "created": outcome.created,
            "name": artifact.original_filename,
            **({"resumed": True} if outcome.resumed else {}),
            **({"deduplicated": True} if outcome.deduplicated else {}),
        },
    )
    return outcome


def add_gcode_revision_to_model(
    *,
    session: Session,
    model: Model,
    staged_path: Path,
    original_filename: str,
    revision_label: str | None,
    revision_status: FileRevisionStatus | None,
    revision_notes: str | None,
    is_recommended: bool,
    design: DesignTarget,
    staged_origin: StagedRemoteObject | None = None,
    ingestion_key: str | None = None,
) -> File:
    """Attach a staged G-code file as a new revision of one Design Version.

    Synchronous and cheap: hash, publish, commit. The revision's slicer
    metadata, detected profiles and thumbnail are derivatives, so the request
    returns as soon as the bytes are durable.
    """
    assert model.id is not None
    blob_hash = sha256_file(staged_path, on_chunk=checkpoint)

    # Revisions follow the model: if it lives in a NAS library, write back there.
    dest = resolve_write_target(
        session,
        model=model,
        original_filename=original_filename,
        collection=None,
        target_library_id=None,
    )

    file_row = persist_artifact(
        session,
        ArtifactCommand(
            model=model,
            staged_path=staged_path,
            original_filename=original_filename,
            file_type=FileType.GCODE,
            blob_hash=blob_hash,
            design=design,
            destination=dest.destination(),
            revision=Revision(
                label=revision_label.strip()
                if revision_label and revision_label.strip()
                else None,
                status=revision_status,
                notes=revision_notes.strip()
                if revision_notes and revision_notes.strip()
                else None,
                is_recommended=is_recommended,
            ),
            ingestion_key=ingestion_key,
            staged_origin=staged_origin,
        ),
    )
    assert file_row.id is not None

    model.updated_at = utcnow()
    session.add(model)
    content_changed(session, "model", [model.id])
    session.commit()
    session.refresh(file_row)
    return file_row


def add_design_version_to_model(
    *,
    session: Session,
    model: Model,
    staged_path: Path,
    original_filename: str,
    parent_ids: tuple[int, ...],
    label: str | None,
    notes: str | None,
    created_by: int | None,
    ingestion_key: str,
    staged_origin: StagedRemoteObject | None = None,
) -> File:
    """Publish a new Design Version whose primary file is the staged geometry.

    The version, its ancestry, its source identity and the File commit in one
    transaction, so no reader sees a version without its geometry. The active
    version is left alone: only an explicit activation changes it.
    """
    assert model.id is not None
    file_type = SUFFIX_TO_FILE_TYPE.get(Path(original_filename).suffix.lower())
    if file_type is None:
        raise OperationError("unsupported_file_type")
    blob_hash = sha256_file(staged_path, on_chunk=checkpoint)
    dest = resolve_write_target(
        session,
        model=model,
        original_filename=original_filename,
        collection=None,
        target_library_id=None,
    )
    file_row = persist_artifact(
        session,
        ArtifactCommand(
            model=model,
            staged_path=staged_path,
            original_filename=original_filename,
            file_type=file_type,
            blob_hash=blob_hash,
            design=NewDesign(
                parent_ids=parent_ids,
                source_sha256=blob_hash,
                label=label.strip() if label and label.strip() else None,
                notes=notes.strip() if notes and notes.strip() else None,
                created_by=created_by,
            ),
            destination=dest.destination(),
            ingestion_key=ingestion_key,
            staged_origin=staged_origin,
        ),
    )
    assert file_row.id is not None
    return file_row
