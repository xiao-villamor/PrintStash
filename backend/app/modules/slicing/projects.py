"""Prepare a private editor view of a project, tied to the exact reviewed geometry."""

from collections.abc import Generator, Iterator
from contextlib import ExitStack, contextmanager
from io import BufferedReader
from pathlib import Path

from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.db.models import User
from app.db.stored_ids import stored_id
from app.modules.storage import artifact_content
from app.schemas.slicing import (
    ProjectIdentity,
    ProjectSource,
    SliceValue,
)

from . import access, imports, workspace


class ProjectDescription(SliceValue):
    manifest: imports.ImportManifest
    project: ProjectSource


@contextmanager
def _prepare(
    session: Session, user: User, item: ProjectIdentity, lifetime: ExitStack
) -> Generator[tuple[ProjectDescription, tuple[Path, ...]]]:
    from .admission import local_check

    lifetime.enter_context(local_check())
    owner, version = stored_id(user), user.auth_version
    source = access.source(
        session,
        user,
        model_id=item.model_id,
        design_version_id=item.design_version_id,
        source_file_id=item.source_file_id,
        source_sha256=item.source_sha256,
        project_format=item.format,
    )
    session.expunge(source)
    session.rollback()
    try:
        with workspace.prepare(
            artifact_content.resolve(source), retain_space=lifetime
        ) as work:
            prepared = imports.inspect_source(
                work.source,
                file_type=source.file_type,
                source_sha256=item.source_sha256,
                directory=work.directory,
            )
            access.source(
                session,
                access.account(session, owner, version),
                model_id=item.model_id,
                design_version_id=item.design_version_id,
                source_file_id=item.source_file_id,
                source_sha256=item.source_sha256,
                project_format=item.format,
            )
            session.rollback()
            yield (
                ProjectDescription(
                    manifest=prepared.manifest,
                    project=imports.receipt(prepared.manifest, acknowledged=False),
                ),
                prepared.parts,
            )
    except artifact_content.ArtifactContentError as exc:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.CONFLICT) from exc


def describe(session: Session, user: User, item: ProjectIdentity) -> ProjectDescription:
    with (
        ExitStack() as lifetime,
        _prepare(session, user, item, lifetime) as (description, _),
    ):
        return description


def _chunks(prefix: bytes, files: tuple[BufferedReader, ...]) -> Generator[bytes]:
    yield prefix
    for stream in files:
        while chunk := stream.read(1024**2):
            yield chunk


class ProjectStream(Iterator[bytes]):
    def __init__(self, chunks: Generator[bytes], lifetime: ExitStack) -> None:
        self._chunks = chunks
        self._lifetime = lifetime

    def close(self) -> None:
        try:
            self._chunks.close()
        finally:
            self._lifetime.close()

    def __next__(self) -> bytes:
        try:
            return next(self._chunks)
        except BaseException:
            self.close()
            raise


def geometry(
    session: Session, user: User, item: ProjectIdentity
) -> tuple[ProjectStream, int]:
    """Four-byte little-endian JSON length, UTF-8 description, then each verified STL."""
    with ExitStack() as lifetime:
        with _prepare(session, user, item, lifetime) as (description, paths):
            files = tuple(lifetime.enter_context(path.open("rb")) for path in paths)
        header = description.model_dump_json().encode()
        prefix = len(header).to_bytes(4, "little") + header
        length = len(prefix) + sum(
            part.size_bytes for part in description.manifest.parts
        )
        return ProjectStream(_chunks(prefix, files), lifetime.pop_all()), length
