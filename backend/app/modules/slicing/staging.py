import hashlib
import os
import stat
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from sqlmodel import Session, col, select

from app.core.cancellation import checkpoint
from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import SliceStage, StagingLease, User
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.ingestion import staging_leases
from app.modules.ingestion.moved_bytes import identity_of_received
from app.modules.storage import storage
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.work.staging_receipts import matches, matching_path
from app.schemas.slicing import (
    MAX_GCODE_BYTES,
    MAX_SOURCE_BYTES,
    SliceStatus,
    StagedSource,
)

from . import access


@dataclass
class Incoming:
    path: Path
    receipt: os.stat_result
    sha256: str
    retained: bool = False


@contextmanager
def _receive(stream: BinaryIO, limit: int) -> Generator[Incoming]:
    path = settings.incoming_dir / uuid4().hex
    digest = hashlib.sha256()
    linked: list[os.stat_result] = []
    try:
        size = storage.stream_to_path(
            stream,
            path,
            max_bytes=limit,
            digest=digest,
            on_linked=linked.append,
            on_chunk=checkpoint,
        )
    except storage.UploadTooLarge as exc:
        raise OperationError(
            "slicing_invalid_source", kind=ErrorKind.TOO_LARGE
        ) from exc
    sha = digest.hexdigest()
    received = (
        linked[0] if linked else identity_of_received(path, digest=sha, size_bytes=size)
    )
    if received is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    item = Incoming(path, received, sha)
    try:
        yield item
    finally:
        if not item.retained:
            staging_leases.quarantine_owned_file(
                path,
                receipt_id=path.name,
                device=received.st_dev,
                inode=received.st_ino,
                ctime_ns=received.st_ctime_ns,
                size_bytes=size,
            )


def _open(path: str | Path) -> BinaryIO:
    try:
        return os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        )
    except OSError as exc:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc


@contextmanager
def gcode(path: Path, sha256: str) -> Generator[Incoming]:
    with _open(path) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_GCODE_BYTES:
            raise OperationError("slicing_failed", kind=ErrorKind.UNPROCESSABLE)
        with _receive(stream, MAX_GCODE_BYTES) as item:
            if item.sha256 != sha256:
                raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
            yield item


@contextmanager
def browser_input(stream: BinaryIO, sha256: str) -> Generator[Incoming]:
    limit = min(64 * 1024**2, settings.max_upload_bytes)
    allocation = CapacityResource.for_path(
        settings.incoming_dir, limit, role="browser slice"
    )
    with (
        CapacityManager(get_session_factory()).hold(
            f"slice:{uuid4().hex}", [allocation], transient=True
        ),
        _receive(stream, limit) as item,
    ):
        if not item.receipt.st_size or item.sha256 != sha256:
            raise OperationError("slicing_browser_output", kind=ErrorKind.UNPROCESSABLE)
        yield item


def attach(
    session: Session, job_id: str, owner_id: int, item: Incoming
) -> StagingLease:
    try:
        lease = staging_leases.create_job_lease(
            session,
            job_id=job_id,
            owner_user_id=owner_id,
            path=item.path,
            size_bytes=item.receipt.st_size,
            sha256=item.sha256,
        )
    except staging_leases.StagingCapacityExceeded as exc:
        raise OperationError("slicing_busy", kind=ErrorKind.CAPACITY) from exc
    except staging_leases.StagingLeaseError as exc:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
    if not matches(lease, item.receipt):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return lease


def retained_output(
    session: Session, job_id: str, owner_id: int, sha256: str
) -> StagingLease:
    leases = staging_leases.job_leases(session, job_id)
    if (
        len(leases) != 1
        or leases[0].owner_user_id != owner_id
        or leases[0].sha256 != sha256
        or matching_path(leases[0]) is None
    ):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return leases[0]


def _validate_stl(item: Incoming) -> None:
    with _open(item.path) as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or not os.path.samestat(info, item.receipt)
            or info.st_ctime_ns != item.receipt.st_ctime_ns
            or info.st_size != item.receipt.st_size
        ):
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
        header = source.read(84)
        triangles = int.from_bytes(header[80:84], "little")
        if triangles and item.receipt.st_size == 84 + triangles * 50:
            return
        if header.lstrip().lower().startswith(b"solid"):
            source.seek(max(0, item.receipt.st_size - 1024))
            tail = source.read(1024)
            if header.isascii() and tail.isascii() and b"endsolid" in tail.lower():
                return
    raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)


def stage(user: User, filename: str, stream: BinaryIO) -> StagedSource:
    try:
        filename = storage.validate_leaf_name(filename)
    except (storage.UnsafeStorageComponent, UnicodeError) as exc:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.INVALID) from exc
    if Path(filename).suffix.lower() != ".stl":
        raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
    factory = get_session_factory()
    limit = min(MAX_SOURCE_BYTES, settings.max_upload_bytes)
    allocation = CapacityResource.for_path(
        settings.incoming_dir, limit, role="slice source"
    )
    with (
        CapacityManager(factory).hold(
            f"slice:{uuid4().hex}", [allocation], transient=True
        ),
        _receive(stream, limit) as item,
    ):
        _validate_stl(item)
        with factory.scoped_session() as session:
            CapacityManager.serialize_admission(session)
            current = access.account(session, user.id, user.auth_version)
            try:
                lease = staging_leases.create_slice_source(
                    session,
                    owner_user_id=stored_id(current),
                    filename=filename,
                    path=item.path,
                    receipt=item.receipt,
                    sha256=item.sha256,
                )
            except staging_leases.StagingCapacityExceeded as exc:
                raise OperationError("slicing_busy", kind=ErrorKind.CAPACITY) from exc
            except staging_leases.StagingLeaseError as exc:
                raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
            source = StagedSource(
                token=lease.id,
                filename=filename,
                size_bytes=lease.size_bytes,
                sha256=item.sha256,
            )
            item.retained = True
            session.commit()
        return source


def _receipts(
    session: Session,
    user: User,
    sources: tuple[StagedSource, ...],
    *,
    lock: bool = False,
    active_job_id: str | None = None,
) -> dict[str, StagingLease]:
    if not sources:
        return {}
    query = (
        select(StagingLease)
        .where(
            col(StagingLease.id).in_([item.token for item in sources]),
            StagingLease.owner_user_id == stored_id(user),
            col(StagingLease.slice_filename).is_not(None),
        )
        .order_by(col(StagingLease.id))
        .execution_options(populate_existing=True)
    )
    leases = session.exec(query.with_for_update() if lock else query).all()
    by_id = {lease.id: lease for lease in leases}
    expired = set()
    now = utcnow()
    for item in sources:
        lease = by_id.get(item.token)
        if (
            lease is None
            or lease.slice_filename != item.filename
            or lease.size_bytes != item.size_bytes
            or lease.sha256 != item.sha256
        ):
            raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
        path = matching_path(lease)
        if path is None:
            raise OperationError("slicing_expired", kind=ErrorKind.GONE)
        if ensure_utc(lease.expires_at) <= now:
            expired.add(item.token)
    if expired and (
        active_job_id is None
        or not expired.issubset(
            staging_leases.active_slice_sources(session, job_id=active_job_id)
        )
    ):
        raise OperationError("slicing_expired", kind=ErrorKind.GONE)
    return by_id


def resolve_many(
    session: Session, user: User, sources: tuple[StagedSource, ...]
) -> dict[str, Path]:
    leases = _receipts(session, user, sources)
    return {token: Path(lease.path) for token, lease in leases.items()}


def retain_sources(
    session: Session,
    user: User,
    sources: tuple[StagedSource, ...],
    until: datetime | None = None,
    *,
    active_job_id: str | None = None,
) -> dict[str, Path]:
    leases = _receipts(session, user, sources, lock=True, active_job_id=active_job_id)
    deadline = until or utcnow() + timedelta(hours=settings.staging_import_lease_hours)
    for lease in leases.values():
        if ensure_utc(lease.expires_at) < ensure_utc(deadline):
            lease.expires_at = deadline
    return {token: Path(lease.path) for token, lease in leases.items()}


def resolve(user: User, source: StagedSource) -> Path:
    with get_session_factory().scoped_session() as session:
        current = access.account(session, user.id, user.auth_version)
        return resolve_many(session, current, (source,))[source.token]


def draft(session: Session, user: User, status: SliceStatus) -> StagingLease:
    if status.stage == SliceStage.EXPIRED:
        raise OperationError("slicing_expired", kind=ErrorKind.GONE)
    if (
        status.stage != SliceStage.COMPLETED
        or status.result is None
        or status.job_id is None
    ):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    leases = staging_leases.job_leases(session, status.job_id)
    if (
        len(leases) != 1
        or leases[0].owner_user_id != stored_id(user)
        or leases[0].sha256 != status.result.sha256
        or ensure_utc(leases[0].expires_at) <= utcnow()
        or matching_path(leases[0]) is None
    ):
        raise OperationError("slicing_expired", kind=ErrorKind.GONE)
    return leases[0]


class LeaseChunks(Iterator[bytes]):
    def __init__(self, lease: StagingLease):
        self._remaining = lease.size_bytes
        self._expected = lease.sha256
        self._digest = hashlib.sha256()
        try:
            self._source = _open(lease.path)
        except OperationError as exc:
            raise OperationError("slicing_expired", kind=ErrorKind.GONE) from exc
        try:
            self._original = os.fstat(self._source.fileno())
            if not matches(lease, self._original):
                raise OperationError("slicing_expired", kind=ErrorKind.GONE)
        except BaseException:
            self.close()
            raise

    def __next__(self) -> bytes:
        if self._source.closed:
            raise StopIteration
        try:
            length = min(self._remaining, 1024**2)
            data = self._source.read(length)
            current = os.fstat(self._source.fileno())
            if (
                len(data) != length
                or current.st_size != self._original.st_size
                or current.st_mtime_ns != self._original.st_mtime_ns
            ):
                raise OSError("slicing_expired")
            self._digest.update(data)
            self._remaining -= len(data)
            if self._remaining == 0:
                if self._digest.hexdigest() != self._expected:
                    raise OSError("slicing_expired")
                self.close()
            return data
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._source.close()


def open_source(
    user: User, source: StagedSource, *, active_job_id: str | None = None
) -> tuple[LeaseChunks, int]:
    with get_session_factory().scoped_session() as session:
        current = access.account(session, user.id, user.auth_version)
        lease = _receipts(session, current, (source,), active_job_id=active_job_id)[
            source.token
        ]
        return LeaseChunks(lease), lease.size_bytes
