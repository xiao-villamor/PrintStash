"""Read the files inside an archive, and inside the archives it holds, in place.

A Library source indexes the models inside its archives without unpacking
them. Each archive is read once, in its own order: a model member streams
through SHA-256 and is never written anywhere, and only an inner archive is
copied out, into its own scratch workspace, because ZIP, 7z and RAR need a
seekable file. A later read of one model extracts just the members on its
way (:func:`extract_member`).

The archive in the source is layer 1. An archive inside it is layer 2, and so
on up to the configured layer limit; folders never count. One inner archive
or entry that cannot be read (encrypted, damaged, over a limit, too deep, an
unsupported format) is skipped with its reason and its siblings are still
read. The limits that bound review (:mod:`nested_archives`) bound this read
too: per archive, across every opened layer together, and the compression
ratio of every archive read, the source's own included.

A member is named by its path in each layer, outermost first (its *chain*);
joined with ``/`` that is its path with each archive as a folder.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from printstash_core.files.archives import ArchiveLimits, ArchivePolicyError

from app.core.config import settings
from app.db.models.types import ArchiveSkipReason

from . import archive_formats
from .archive_formats import ArchiveFormat
from .nested_archives import (
    RATIO_FLOOR_BYTES,
    NestedLimits,
    SkippedArchive,
    Workspace,
    skip_reason,
    unsupported_archive_name,
)


def configured_limits() -> NestedLimits:
    """The archive limits, layer limit and compression ratio from settings."""
    return NestedLimits(
        archive=ArchiveLimits(
            max_entries=settings.max_archive_entries,
            max_entry_bytes=settings.max_archive_entry_mb * 1024 * 1024,
            max_total_bytes=settings.max_archive_uncompressed_mb * 1024 * 1024,
            max_central_directory_bytes=(
                settings.max_archive_central_directory_mb * 1024 * 1024
            ),
            max_path_bytes=settings.max_archive_path_bytes,
            max_depth=settings.max_archive_depth,
        ),
        layers=settings.max_archive_layers,
        compression_ratio=settings.max_archive_compression_ratio,
    )


def member_name(name: str) -> str:
    """A member's name as a chain records it: ``/`` separates its folders."""
    return name.replace("\\", "/")


@dataclass(frozen=True)
class FoundMember:
    """A wanted file inside an archive: where, how large, and its SHA-256."""

    chain: tuple[str, ...]
    size: int
    sha256: str

    @property
    def path(self) -> str:
        """Its path inside the outer archive, each inner archive a folder."""
        return "/".join(self.chain)


@dataclass(frozen=True)
class ArchiveContents:
    """What reading an archive found, and every part of it that was skipped."""

    members: tuple[FoundMember, ...]
    skipped: tuple[SkippedArchive, ...]


@dataclass(frozen=True)
class RefusedArchive:
    """The archive itself could not be read: none of its members are known."""

    reason: ArchiveSkipReason


class _Skip(Exception):
    def __init__(self, reason: ArchiveSkipReason) -> None:
        self.reason = reason
        super().__init__(reason.value)


class _Digest:
    """A target that only hashes: a model member is never written to disk."""

    def __init__(self) -> None:
        self.hash = hashlib.sha256()

    def write(self, chunk: bytes, /) -> int:
        self.hash.update(chunk)
        return len(chunk)

    def close(self) -> None:
        return None


@dataclass(frozen=True)
class _Spilled:
    name: str
    size: int
    path: Path
    workspace: ExitStack


@dataclass
class _Walk:
    limits: NestedLimits
    wanted: Callable[[str], bool]
    workspace: Workspace
    on_chunk: Callable[[], None]
    files: int = 0
    inflated: int = 0
    skipped: list[SkippedArchive] = field(default_factory=list)

    def opens(self, name: str, layer: int) -> bool:
        """Whether a member named *name* in a *layer* archive is read as one."""
        return archive_formats.named_format(name) is not None and (
            layer < self.limits.layers
        )

    def read(
        self, path: Path, archive: ArchiveFormat, chain: tuple[str, ...], layer: int
    ) -> list[FoundMember]:
        """The wanted members of one archive and those inside it, or _Skip."""

        def keep(name: str, _size: int) -> bool:
            normalized = member_name(name)
            return self.wanted(normalized) or self.opens(normalized, layer)

        try:
            counts = archive_formats.count_members(
                path,
                archive,
                limits=self.limits.archive,
                keep=keep,
                on_chunk=self.on_chunk,
                skip_encrypted=True,
            )
        except ArchivePolicyError as exc:
            raise _Skip(skip_reason(exc)) from exc
        self._admit(counts, path.stat().st_size)
        skipped_before = len(self.skipped)
        try:
            return self._read_admitted(path, archive, chain, layer, keep)
        except BaseException:
            self.files -= counts.files
            self.inflated -= counts.inflated_bytes
            del self.skipped[skipped_before:]
            raise

    def _admit(self, counts: archive_formats.MemberCounts, compressed: int) -> None:
        """Charge one archive to the limits every opened layer shares."""
        if (
            counts.inflated_bytes > RATIO_FLOOR_BYTES
            and counts.inflated_bytes
            > self.limits.compression_ratio * max(compressed, 1)
        ):
            raise _Skip(ArchiveSkipReason.COMPRESSION_RATIO)
        if self.files + counts.files > self.limits.archive.max_entries:
            raise _Skip(ArchiveSkipReason.TOO_MANY_ENTRIES)
        if self.inflated + counts.inflated_bytes > self.limits.archive.max_total_bytes:
            raise _Skip(ArchiveSkipReason.TOO_LARGE)
        self.files += counts.files
        self.inflated += counts.inflated_bytes

    def _read_admitted(
        self,
        path: Path,
        archive: ArchiveFormat,
        chain: tuple[str, ...],
        layer: int,
        keep: Callable[[str, int], bool],
    ) -> list[FoundMember]:
        found: list[FoundMember] = []
        inner: list[_Spilled] = []

        def note(name: str, size: int) -> bool:
            normalized = member_name(name)
            reason = None
            if unsupported_archive_name(normalized):
                reason = ArchiveSkipReason.UNSUPPORTED_FORMAT
            elif archive_formats.named_format(
                normalized
            ) is not None and not self.opens(normalized, layer):
                reason = ArchiveSkipReason.LAYER_LIMIT
            if reason is not None:
                self.skipped.append(
                    SkippedArchive(
                        "/".join((*chain, normalized)), layer + 1, size, reason
                    )
                )
            return keep(name, size)

        @contextmanager
        def digest(full: tuple[str, ...], size: int) -> Iterator[_Digest]:
            target = _Digest()
            yield target
            found.append(FoundMember(full, size, target.hash.hexdigest()))

        @contextmanager
        def spill(name: str, size: int) -> Iterator[archive_formats.Writable]:
            owned = ExitStack()
            try:
                directory = owned.enter_context(self.workspace(max(size, 1)))
                target = directory / "inner"
                with target.open("wb") as output:
                    yield output
                inner.append(_Spilled(name, size, target, owned.pop_all()))
            finally:
                owned.close()

        def open_target(name: str, size: int):
            normalized = member_name(name)
            if self.opens(normalized, layer):
                return spill(normalized, size)
            return digest((*chain, normalized), size)

        def encrypted(name: str, size: int) -> None:
            self.skipped.append(
                SkippedArchive(
                    "/".join((*chain, member_name(name))),
                    layer,
                    size,
                    ArchiveSkipReason.ENCRYPTED,
                )
            )

        try:
            try:
                archive_formats.read_members(
                    path,
                    archive,
                    limits=self.limits.archive,
                    keep=note,
                    open_target=open_target,
                    on_chunk=self.on_chunk,
                    on_encrypted=encrypted,
                )
            except ArchivePolicyError as exc:
                raise _Skip(skip_reason(exc)) from exc
            for spilled in inner:
                with spilled.workspace:
                    inner_format = archive_formats.named_format(spilled.name)
                    assert inner_format is not None
                    try:
                        found.extend(
                            self.read(
                                spilled.path,
                                inner_format,
                                (*chain, spilled.name),
                                layer + 1,
                            )
                        )
                    except _Skip as skip:
                        self.skipped.append(
                            SkippedArchive(
                                "/".join((*chain, spilled.name)),
                                layer + 1,
                                spilled.size,
                                skip.reason,
                            )
                        )
        finally:
            for spilled in inner:
                spilled.workspace.close()
        return found


def walk_members(
    path: Path,
    archive: ArchiveFormat,
    *,
    limits: NestedLimits,
    wanted: Callable[[str], bool],
    workspace: Workspace,
    on_chunk: Callable[[], None],
) -> ArchiveContents | RefusedArchive:
    """The members of *path* (layer 1) that *wanted* names, inner archives opened.

    *wanted* receives a member's name inside its own archive. A member whose
    path inside the outer archive breaks the path limits, or repeats another
    member's path, is skipped like an entry an archive refused.
    """
    walk = _Walk(limits, wanted, workspace, on_chunk)
    try:
        members = walk.read(path, archive, (), 1)
    except _Skip as skip:
        return RefusedArchive(skip.reason)
    kept: list[FoundMember] = []
    seen: set[str] = set()
    for member in members:
        folded = unicodedata.normalize("NFC", member.path).casefold()
        reason = None
        if len(member.path.encode("utf-8")) > limits.archive.max_path_bytes or (
            len(PurePosixPath(member.path).parts) > limits.archive.max_depth + 1
        ):
            reason = ArchiveSkipReason.PATH_TOO_DEEP
        elif folded in seen:
            reason = ArchiveSkipReason.DUPLICATE_ENTRY
        if reason is not None:
            walk.skipped.append(
                SkippedArchive(member.path, len(member.chain), member.size, reason)
            )
            continue
        seen.add(folded)
        kept.append(member)
    return ArchiveContents(tuple(kept), tuple(walk.skipped))


class MemberNotFound(LookupError):
    """The chain no longer leads to exactly one member."""


def extract_member(
    path: Path,
    archive: ArchiveFormat,
    chain: tuple[str, ...],
    destination: Path,
    *,
    limits: NestedLimits,
    workspace: Workspace,
    on_chunk: Callable[[], None],
) -> None:
    """Write the member *chain* names inside *path* to *destination*.

    Only the archives on the way are copied out, each into its own
    workspace; every other member is passed over. Raises
    :class:`MemberNotFound` when a layer no longer holds the next name, and
    ``ArchivePolicyError`` when a layer is refused by the archive limits.
    """
    if not chain or len(chain) > limits.layers:
        raise MemberNotFound("/".join(chain))
    with ExitStack() as stack:
        current, current_format = path, archive
        for depth, name in enumerate(chain):
            last = depth == len(chain) - 1
            written: list[Path] = []

            @contextmanager
            def target(_name: str, size: int, *, last: bool = last, written=written):
                output_path = (
                    destination
                    if last
                    else stack.enter_context(workspace(max(size, 1))) / "inner"
                )
                with output_path.open("wb") as output:
                    yield output
                written.append(output_path)

            archive_formats.read_members(
                current,
                current_format,
                limits=limits.archive,
                keep=lambda member, _size, name=name: member_name(member) == name,
                open_target=target,
                on_chunk=on_chunk,
                on_encrypted=lambda _member, _size: None,
            )
            if len(written) != 1:
                raise MemberNotFound("/".join(chain))
            if not last:
                next_format = archive_formats.named_format(name)
                if next_format is None:
                    raise MemberNotFound("/".join(chain))
                current, current_format = written[0], next_format
