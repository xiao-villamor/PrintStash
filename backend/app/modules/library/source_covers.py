"""Private storage lifecycle for representative provenance-source covers."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, replace

from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    ModelProvenanceSource,
    ModelSourceCover,
    OwnedStorageObject,
    StagingLease,
    StorageObjectState,
)
from app.db.transactions import begin_write
from app.modules.media.source_cover_processing import process_source_cover_upload
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageBackend,
    StorageTier,
)
from app.modules.storage.storage_deletion import (
    PreparedOwnedDeletion,
    enqueue_prepared_owned_deletion,
    enqueue_prevalidated_receipt,
    prepare_owned_key_deletion,
)
from app.modules.storage.storage_ownership import (
    adopt_publication,
    prepare_bytes,
    provider_ref_for_backend,
)
from app.modules.storage.storage_publication import (
    PendingPublication,
    PublicationReservation,
    VerifiedPublication,
    lock_publication_locator,
    same_creation,
)
from app.modules.storage.storage_receipts import owned_receipt

logger = get_logger(__name__)


@dataclass(frozen=True)
class SourceCoverCandidate:
    """Immutable bytes awaiting the caller's source and completion authority.

    ``replaces_key`` is where the cover pointed when the bytes were prepared.
    ``previous`` retires those bytes, and is absent when nothing proves they are owned.
    """

    provenance_source_id: int
    actor_id: int | None
    content_type: str
    publication: PendingPublication
    replaces_key: str | None
    previous: PreparedOwnedDeletion | None
    position: int = 0


@dataclass(frozen=True)
class StaleSourceImage:
    """A gallery image the latest capture of its source no longer carries."""

    provenance_source_id: int
    cover_id: int
    position: int
    deletion: PreparedOwnedDeletion


class SourceCoverChangedError(RuntimeError):
    """The observed cover no longer belongs to the preparation generation."""


def _verify_by_content(backend: StorageBackend) -> bool:
    """Below the verified tier a creation receipt never matches again (FUSE,
    NFS, SMB), so a cover's recorded SHA-256 is its only proof of ownership."""
    return backend.capabilities.tier is not StorageTier.VERIFIED


def prepare_candidate(
    session: Session,
    backend: StorageBackend,
    *,
    provenance_source_id: int,
    actor_id: int | None,
    data: bytes,
    content_type: str | None,
    position: int = 0,
    minimum_frame: tuple[int, int] | None = None,
) -> SourceCoverCandidate:
    """Publish private bytes without inserting a cover or changing visible bytes.

    The shared publication reservation owns process-kill recovery. A candidate
    can become visible only through attach_candidate followed by adoption in
    the caller's fenced transaction. Storage probes happen entirely here.

    A cover that still has a lease never finished its publication. It can be replaced
    without proof of who owns the bytes under it, and those bytes are left alone. Any
    other cover without that proof is refused.
    """
    if position < 0:
        raise ValueError("invalid_source_image_position")
    processed = process_source_cover_upload(
        data, content_type, minimum_frame=minimum_frame
    )
    with session.no_autoflush:
        existing = get(session, provenance_source_id, position=position)
        replaces_key = existing.storage_key if existing is not None else None
        unfinished = (
            existing is not None
            and existing.id is not None
            and _cover_lease(session, existing.id) is not None
        )
        previous = (
            prepare_owned_key_deletion(
                session,
                backend,
                existing.storage_key,
                resource_kind="model_source_cover",
                resource_id=existing.id,
                required_proof=not unfinished,
                allow_unverified=_verify_by_content(backend),
            )
            if existing is not None
            else None
        )
    canonical = backend.source_cover_key(provenance_source_id)
    stem, separator, extension = canonical.rpartition(".")
    key = (
        f"{stem}.{uuid.uuid4().hex}.{extension}"
        if separator
        else f"{canonical}.{uuid.uuid4().hex}"
    )
    publication = prepare_bytes(
        session,
        backend,
        key,
        processed.data,
        object_kind="model_source_cover",
        sha256=hashlib.sha256(processed.data).hexdigest(),
    )
    return SourceCoverCandidate(
        provenance_source_id,
        actor_id,
        processed.content_type,
        publication,
        replaces_key,
        previous,
        position,
    )


def attach_candidate(
    session: Session, candidate: SourceCoverCandidate
) -> ModelSourceCover:
    """Lock source then cover and switch its pointer; do not acquire anchors yet."""
    begin_write(session, immediate=True)
    source = session.exec(
        select(ModelProvenanceSource)
        .where(ModelProvenanceSource.id == candidate.provenance_source_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if source is None:
        raise SourceCoverChangedError("source_cover_source_removed")
    cover = session.exec(
        select(ModelSourceCover)
        .where(
            ModelSourceCover.provenance_source_id == candidate.provenance_source_id,
            ModelSourceCover.position == candidate.position,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if (cover.storage_key if cover else None) != candidate.replaces_key:
        raise SourceCoverChangedError("source_cover_changed")
    receipt = candidate.publication.receipt
    if cover is None:
        cover = ModelSourceCover(
            provenance_source_id=candidate.provenance_source_id,
            position=candidate.position,
            storage_key=receipt.key,
            created_by=candidate.actor_id,
            size_bytes=receipt.size,
            content_type=candidate.content_type,
        )
    else:
        cover.storage_key = receipt.key
        cover.size_bytes = receipt.size
        cover.content_type = candidate.content_type
        cover.updated_at = utcnow()
    session.add(cover)
    if cover.id is not None:
        for lease in session.exec(
            select(StagingLease)
            .where(StagingLease.model_source_cover_id == cover.id)
            .with_for_update()
        ).all():
            session.delete(lease)
    session.flush()
    return cover


def adopt_candidate(session: Session, candidate: SourceCoverCandidate) -> None:
    """Attach and retire exact receipts after every caller domain lock/mutation."""
    operations: list[tuple[str, PendingPublication | PreparedOwnedDeletion]] = [
        (candidate.publication.receipt.key, candidate.publication)
    ]
    if candidate.previous is not None:
        operations.append((candidate.previous.receipt.key, candidate.previous))
    for _key, operation in sorted(operations, key=lambda item: item[0]):
        if isinstance(operation, PreparedOwnedDeletion):
            enqueue_prepared_owned_deletion(session, operation, required_proof=True)
        else:
            adopt_publication(session, operation)


def prepare_stale_images(
    session: Session,
    backend: StorageBackend,
    *,
    provenance_source_id: int,
    image_count: int,
) -> list[StaleSourceImage]:
    """Prove ownership of gallery images past a new capture's last position.

    A capture replaces positions ``0..image_count-1`` in place. An earlier
    capture with more images would otherwise keep its tail, so the gallery
    shows images the user left out, some of them twice. Storage probes happen
    here, before the caller takes its completion locks.
    """
    if image_count < 1:
        raise ValueError("invalid_source_image_count")
    with session.no_autoflush:
        stale = session.exec(
            select(ModelSourceCover)
            .where(
                ModelSourceCover.provenance_source_id == provenance_source_id,
                ModelSourceCover.position >= image_count,
            )
            .order_by(col(ModelSourceCover.position))
        ).all()
        prepared: list[StaleSourceImage] = []
        for cover in stale:
            assert cover.id is not None
            deletion = prepare_owned_key_deletion(
                session,
                backend,
                cover.storage_key,
                resource_kind="model_source_cover",
                resource_id=cover.id,
                required_proof=True,
                allow_unverified=_verify_by_content(backend),
            )
            assert deletion is not None
            prepared.append(
                StaleSourceImage(
                    provenance_source_id, cover.id, cover.position, deletion
                )
            )
    return prepared


def detach_stale_image(session: Session, stale: StaleSourceImage) -> None:
    """Remove the gallery row under the caller's source and cover locks."""
    begin_write(session, immediate=True)
    cover = session.exec(
        select(ModelSourceCover)
        .where(ModelSourceCover.id == stale.cover_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if (
        cover is None
        or cover.provenance_source_id != stale.provenance_source_id
        or cover.position != stale.position
        or cover.storage_key != stale.deletion.receipt.key
    ):
        raise SourceCoverChangedError("source_cover_changed")
    for lease in session.exec(
        select(StagingLease)
        .where(StagingLease.model_source_cover_id == cover.id)
        .with_for_update()
    ).all():
        session.delete(lease)
    session.delete(cover)
    session.flush()


def retire_stale_image(session: Session, stale: StaleSourceImage) -> None:
    """Queue the removed image's bytes once its row is gone."""
    enqueue_prepared_owned_deletion(session, stale.deletion, required_proof=True)


class _ReceiptBindingError(RuntimeError):
    """Persisted receipt cannot be safely used by the active backend."""


def _bind_receipt(backend: StorageBackend, receipt: CreationReceipt) -> CreationReceipt:
    """Attach the active destination identity to a newly returned receipt."""
    expected_ref = provider_ref_for_backend(backend, namespace=receipt.namespace)
    if receipt.provider_ref not in (None, expected_ref):
        raise _ReceiptBindingError("storage_receipt_provider_identity_mismatch")
    return replace(receipt, provider_ref=receipt.provider_ref or expected_ref)


def _backend_scope(backend: StorageBackend, key: str) -> tuple[str, str, str]:
    """Resolve a backend scope while retaining compatibility with test fakes."""
    try:
        name = str(backend.backend_name)
    except AttributeError:
        name = "unknown"
    try:
        namespace = str(backend.namespace_for(key))
    except AttributeError, NotImplementedError, TypeError, ValueError:
        namespace = "unknown"
    return name, namespace, provider_ref_for_backend(backend, namespace=namespace)


def _receipt_from_json(value: str | None) -> CreationReceipt | None:
    try:
        raw = json.loads(value or "")
        if not isinstance(raw, dict):
            return None
        return CreationReceipt(**raw)
    except TypeError, ValueError:
        return None


def _cover_lease(session: Session, cover_id: int) -> StagingLease | None:
    return session.exec(
        select(StagingLease).where(StagingLease.model_source_cover_id == cover_id)
    ).first()


def _recover_pending_cover(
    session: Session,
    backend: StorageBackend,
    *,
    cover: ModelSourceCover,
    lease: StagingLease,
) -> CreationReceipt | None:
    """Reconcile a cover object published before its receipt was committed."""
    receipt = _receipt_from_json(lease.receipt_json)
    if receipt is not None:
        try:
            expected_ref = provider_ref_for_backend(
                backend, namespace=receipt.namespace
            )
            backend_name, _namespace, _provider_ref = _backend_scope(
                backend, receipt.namespace
            )
            if receipt.provider_ref is None and backend_name not in {
                "local",
                "unknown",
            }:
                raise _ReceiptBindingError("storage_receipt_provider_identity_missing")
            if receipt.provider_ref not in (None, expected_ref):
                raise _ReceiptBindingError("storage_receipt_provider_identity_mismatch")
            if backend.creation_matches(receipt):
                return replace(
                    receipt, provider_ref=receipt.provider_ref or expected_ref
                )
        except Exception:
            raise
    try:
        receipt = backend.adopt_existing(
            lease.destination_key or cover.storage_key,
            expected_size=lease.size_bytes,
            expected_sha256=lease.sha256,
        )
    except FileNotFoundError, OSError, RuntimeError, ValueError, NotImplementedError:
        return None
    if not isinstance(receipt, CreationReceipt):
        return None
    if (
        receipt.key != (lease.destination_key or cover.storage_key)
        or receipt.size != lease.size_bytes
    ):
        return None
    return _bind_receipt(backend, receipt)


@dataclass(frozen=True)
class _CoverRecoveryIdentity:
    cover_id: int
    source_id: int
    lease_id: str
    key: str
    backend: str
    namespace: str
    provider_ref: str
    receipt_json: str | None
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class _ObservedCoverProof:
    reservation: PublicationReservation
    state: StorageObjectState
    receipt: CreationReceipt | None


@dataclass(frozen=True)
class _AbsentCoverRecovery:
    identity: _CoverRecoveryIdentity
    proofs: tuple[_ObservedCoverProof, ...]


@dataclass(frozen=True)
class _PublishedCoverRecovery:
    identity: _CoverRecoveryIdentity
    publication: VerifiedPublication


_CoverRecovery = _AbsentCoverRecovery | _PublishedCoverRecovery


def _cover_recovery_identity(backend, cover, lease) -> _CoverRecoveryIdentity:
    if cover.id is None:
        raise RuntimeError("cover_pending_intent_missing")
    key = lease.destination_key or cover.storage_key
    name, namespace, provider_ref = _backend_scope(backend, key)
    return _CoverRecoveryIdentity(
        cover.id,
        cover.provenance_source_id,
        lease.id,
        key,
        name,
        namespace,
        provider_ref,
        lease.receipt_json,
        lease.size_bytes,
        lease.sha256,
    )


def _cover_proofs(session: Session, identity: _CoverRecoveryIdentity):
    return session.exec(
        select(OwnedStorageObject)
        .where(
            OwnedStorageObject.backend == identity.backend,
            OwnedStorageObject.namespace == identity.namespace,
            OwnedStorageObject.provider_ref == identity.provider_ref,
            OwnedStorageObject.key == identity.key,
            OwnedStorageObject.state != StorageObjectState.RETIRING,
        )
        .execution_options(populate_existing=True)
    ).all()


def _prepare_absent_cover(session, backend, *, cover, lease):
    identity = _cover_recovery_identity(backend, cover, lease)
    proofs = tuple(
        _ObservedCoverProof(
            PublicationReservation.of(proof),
            proof.state,
            owned_receipt(proof)
            if proof.token is not None and proof.size_bytes is not None
            else None,
        )
        for proof in _cover_proofs(session, identity)
    )
    try:
        info = backend.object_info(identity.key)
    except Exception:
        # Unknown is not absent: the cover stays and the next sweep asks again.
        logger.warning(
            "source cover absence probe failed cover_id=%s", cover.id, exc_info=True
        )
        return None
    return _AbsentCoverRecovery(identity, proofs) if info is None else None


def _apply_cover_recoveries(session: Session, recoveries: list[_CoverRecovery]) -> int:
    """All domain locks first, then all locator anchors, followed by SQL only."""
    if not recoveries:
        return 0
    begin_write(session, immediate=True)
    identities = [recovery.identity for recovery in recoveries]
    for source_id in sorted({identity.source_id for identity in identities}):
        session.exec(
            select(ModelProvenanceSource)
            .where(ModelProvenanceSource.id == source_id)
            .with_for_update()
        ).all()
    for cover_id in sorted({identity.cover_id for identity in identities}):
        session.exec(
            select(ModelSourceCover)
            .where(ModelSourceCover.id == cover_id)
            .with_for_update()
        ).all()
    for lease_id in sorted({identity.lease_id for identity in identities}):
        session.exec(
            select(StagingLease).where(StagingLease.id == lease_id).with_for_update()
        ).all()
    for identity in sorted(
        identities, key=lambda item: (item.backend, item.namespace, item.key)
    ):
        lock_publication_locator(
            session,
            backend=identity.backend,
            namespace=identity.namespace,
            key=identity.key,
        )
    recovered = 0
    for recovery in recoveries:
        identity = recovery.identity
        cover = session.get(ModelSourceCover, identity.cover_id, populate_existing=True)
        lease = session.get(StagingLease, identity.lease_id, populate_existing=True)
        if (
            cover is None
            or lease is None
            or cover.storage_key != identity.key
            or lease.model_source_cover_id != cover.id
            or lease.receipt_json != identity.receipt_json
            or lease.size_bytes != identity.size_bytes
            or lease.sha256 != identity.sha256
        ):
            continue
        if isinstance(recovery, _AbsentCoverRecovery):
            current = _cover_proofs(session, identity)
            observed = {proof.reservation: proof for proof in recovery.proofs}
            if len(current) != len(observed):
                continue
            unchanged = True
            for proof in current:
                previous = observed.get(PublicationReservation.of(proof))
                receipt = (
                    owned_receipt(proof)
                    if proof.token is not None and proof.size_bytes is not None
                    else None
                )
                if (
                    previous is None
                    or previous.state is not proof.state
                    or (
                        (previous.receipt is None) != (receipt is None)
                        or (
                            receipt is not None
                            and (
                                previous.receipt is None
                                or not same_creation(previous.receipt, receipt)
                            )
                        )
                    )
                ):
                    unchanged = False
                    break
            if not unchanged:
                continue
            for proof in current:
                proof.state = StorageObjectState.RETIRING
                proof.next_recovery_at = None
                session.add(proof)
                if proof.token is not None and proof.size_bytes is not None:
                    enqueue_prevalidated_receipt(
                        session,
                        owned_receipt(proof),
                        object_kind=proof.object_kind,
                        sha256=proof.sha256,
                    )
            session.delete(lease)
            session.flush()
            session.delete(cover)
        else:
            cover.size_bytes = identity.size_bytes
            cover.updated_at = utcnow()
            session.add(cover)
            session.delete(lease)
            session.flush()
            adopt_publication(session, recovery.publication)
        recovered += 1
    session.flush()
    return recovered


def expire_pending_many(
    session: Session, backend: StorageBackend, *, leases: list[StagingLease]
) -> int:
    """Probe the complete batch before locking domain rows or storage anchors."""
    recoveries: list[_CoverRecovery] = []
    with session.no_autoflush:
        for lease in leases:
            if lease.model_source_cover_id is None:
                continue
            cover = session.get(ModelSourceCover, lease.model_source_cover_id)
            if cover is None:
                continue
            identity = _cover_recovery_identity(backend, cover, lease)
            try:
                receipt = _recover_pending_cover(
                    session, backend, cover=cover, lease=lease
                )
            except Exception:
                # Retryable: the lease stays, so the next sweep tries again.
                logger.warning(
                    "source cover recovery deferred cover_id=%s",
                    cover.id,
                    exc_info=True,
                )
                continue
            if receipt is None:
                prepared = _prepare_absent_cover(
                    session, backend, cover=cover, lease=lease
                )
                if prepared is not None:
                    recoveries.append(prepared)
            else:
                recoveries.append(
                    _PublishedCoverRecovery(
                        identity,
                        VerifiedPublication(
                            receipt, "model_source_cover", lease.sha256
                        ),
                    )
                )
    return _apply_cover_recoveries(session, recoveries)


def expire_pending(
    session: Session, backend: StorageBackend, *, lease: StagingLease
) -> bool:
    return bool(expire_pending_many(session, backend, leases=[lease]))


def reconcile_pending(session: Session, backend: StorageBackend) -> int:
    """Recover legacy cover leases; immutable candidates remain private orphans."""
    leases = list(
        session.exec(
            select(StagingLease).where(
                col(StagingLease.model_source_cover_id).is_not(None)
            )
        ).all()
    )
    return expire_pending_many(session, backend, leases=leases)


def get(
    session: Session, provenance_source_id: int, *, position: int = 0
) -> ModelSourceCover | None:
    return session.exec(
        select(ModelSourceCover).where(
            ModelSourceCover.provenance_source_id == provenance_source_id,
            ModelSourceCover.position == position,
        )
    ).first()


def delete(
    session: Session, backend: StorageBackend, provenance_source_id: int
) -> bool:
    """Prepare storage evidence, then delete under source/cover authority locks."""
    observed = get(session, provenance_source_id)
    if observed is None:
        return False
    prepared = prepare_owned_key_deletion(
        session,
        backend,
        observed.storage_key,
        required_proof=True,
        resource_kind="model_source_cover",
        resource_id=observed.id,
        allow_unverified=_verify_by_content(backend),
    )
    assert prepared is not None
    begin_write(session, immediate=True)
    session.exec(
        select(ModelProvenanceSource)
        .where(ModelProvenanceSource.id == provenance_source_id)
        .with_for_update()
    ).all()
    cover = session.exec(
        select(ModelSourceCover)
        .where(
            ModelSourceCover.provenance_source_id == provenance_source_id,
            ModelSourceCover.position == 0,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if (
        cover is None
        or cover.id != prepared.resource_id
        or cover.storage_key != prepared.receipt.key
    ):
        raise SourceCoverChangedError("source_cover_changed")
    session.delete(cover)
    session.flush()
    enqueue_prepared_owned_deletion(session, prepared, required_proof=True)
    return True
