"""Archives inside an archive, opened as folders of one reviewable ZIP.

The review flow reads one ZIP. An archive member of that ZIP (layer 2), and
an archive inside that one (layer 3), are expanded in place: the member
``parts/arm.rar`` becomes the folder ``parts/arm.rar/`` holding its files. The
uploaded archive is layer 1, folders never count as layers, and formats mix
freely at any layer.

One inner archive that cannot be opened (encrypted, damaged, over a limit,
too deep, an unsupported format) is skipped with its reason; its siblings are
unaffected. A skipped archive is reported beside the view, never inside it. The archive limits
apply to each archive and to every opened layer together, and an inner
archive must also stay under the compression-ratio cap.

Each inner archive is written to its own scratch workspace, sized by its plan
before any member is copied, so a failure is discarded with its workspace and
never leaves part of an archive in the view. The view is assembled once every
layer is known. Its bytes depend only on the source archive and the limits,
so a review and its later import see the same entry ids.
"""

from __future__ import annotations

import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol

from printstash_core.files.archives import (
    ArchiveLimits,
    ArchivePolicyError,
    inspect_archive,
)

from app.db.models.types import ArchiveSkipReason

from . import archive_formats

# Below this many inflated bytes the ratio says nothing: an archive of one tiny
# or empty file has a huge ratio and is harmless.
RATIO_FLOOR_BYTES = 1024 * 1024
_CHUNK = 1024 * 1024
# General purpose flag bit 0: the member is encrypted.
_ZIP_ENCRYPTED = 0x1

# Archive suffixes that name an archive this server cannot open. Longest first.
UNSUPPORTED_ARCHIVE_SUFFIXES: tuple[str, ...] = (
    ".tar.zst",
    ".tar.lz4",
    ".tar.lz",
    ".tzst",
    ".zst",
    ".lz4",
    ".lz",
    ".gz",
    ".bz2",
    ".xz",
    ".cab",
    ".lzh",
    ".lha",
    ".arj",
    ".ace",
    ".zipx",
)


_POLICY_REASONS: dict[str, ArchiveSkipReason] = {
    "archive_encrypted": ArchiveSkipReason.ENCRYPTED,
    "archive_invalid": ArchiveSkipReason.CORRUPT,
    "archive_format_unavailable": ArchiveSkipReason.FORMAT_UNAVAILABLE,
    "archive_too_many_entries": ArchiveSkipReason.TOO_MANY_ENTRIES,
    "archive_too_large": ArchiveSkipReason.TOO_LARGE,
    "archive_entry_too_large": ArchiveSkipReason.TOO_LARGE,
    "archive_path_too_deep": ArchiveSkipReason.PATH_TOO_DEEP,
    "archive_unsafe_entry": ArchiveSkipReason.UNSAFE_ENTRY,
    "archive_duplicate_entry": ArchiveSkipReason.DUPLICATE_ENTRY,
}


def skip_reason(error: ArchivePolicyError) -> ArchiveSkipReason:
    """The skip reason of an archive policy refusal; an unknown code is a bug."""
    return _POLICY_REASONS[error.code]


class _Skip(Exception):
    def __init__(self, reason: ArchiveSkipReason) -> None:
        self.reason = reason
        super().__init__(reason.value)


@dataclass(frozen=True)
class ExpandedArchive:
    """An inner archive shown as a folder; ``path`` is its folder in the view."""

    path: str
    layer: int


@dataclass(frozen=True)
class SkippedArchive:
    """An inner archive that was not opened, and why; ``path`` names its file."""

    path: str
    layer: int
    size_bytes: int
    reason: ArchiveSkipReason


@dataclass(frozen=True)
class NestedLimits:
    archive: ArchiveLimits
    layers: int
    compression_ratio: int


@dataclass(frozen=True)
class ArchiveView:
    """One ZIP holding every reviewable entry, and what happened to each archive."""

    path: Path
    expanded: tuple[ExpandedArchive, ...]
    skipped: tuple[SkippedArchive, ...]


class Workspace(Protocol):
    """A private directory with room for *max_bytes*, removed on exit."""

    def __call__(self, max_bytes: int) -> AbstractContextManager[Path]: ...


def unsupported_archive_name(name: str) -> bool:
    """Whether *name* says it is an archive in a format this server cannot open.

    A supported name wins: ``pack.tar.gz`` is a TAR, not a lone ``.gz``.
    """
    if archive_formats.named_format(name) is not None:
        return False
    lower = name.lower()
    return any(lower.endswith(suffix) for suffix in UNSUPPORTED_ARCHIVE_SUFFIXES)


def archive_name(name: str) -> bool:
    """Whether a member's name says it is an archive, openable or not."""
    return archive_formats.named_format(name) is not None or unsupported_archive_name(
        name
    )


@dataclass(frozen=True)
class _Copy:
    """One file copied from its layer into the review ZIP."""

    name: str
    member: str
    size: int

    @property
    def stored_bytes(self) -> int:
        return archive_formats.stored_member_bytes(self.name, self.size)


@dataclass
class _Layer:
    """Keep directory order so assembly needs a reader only for each active layer."""

    source: Path
    members: list[_Copy | _Layer] = field(default_factory=list)

    @property
    def stored_bytes(self) -> int:
        return sum(member.stored_bytes for member in self.members)

    def write_to(self, output: archive_formats.StoredZip) -> None:
        with zipfile.ZipFile(self.source) as archive:
            for member in self.members:
                if isinstance(member, _Layer):
                    member.write_to(output)
                    continue
                try:
                    with archive.open(member.member) as data:
                        output.add(member.name, member.size, data)
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
                    raise ArchivePolicyError("archive_invalid") from exc


@dataclass
class _Expansion:
    limits: NestedLimits
    workspace: Workspace
    on_chunk: Callable[[], None]
    stack: ExitStack
    files: int
    inflated: int
    names: set[str]
    expanded: list[ExpandedArchive] = field(default_factory=list)
    skipped: list[SkippedArchive] = field(default_factory=list)

    def expand(self, source: Path, prefix: str, layer: int) -> _Layer:
        """Read the central directory once for all siblings in this layer."""
        result = _Layer(source)
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = prefix + info.filename.replace("\\", "/")
                if not archive_name(info.filename):
                    result.members.append(_Copy(name, info.filename, info.file_size))
                    continue
                try:
                    if unsupported_archive_name(info.filename):
                        raise _Skip(ArchiveSkipReason.UNSUPPORTED_FORMAT)
                    if layer + 1 > self.limits.layers:
                        raise _Skip(ArchiveSkipReason.LAYER_LIMIT)
                    child = self._open(archive, info, name)
                except _Skip as skip:
                    self.skipped.append(
                        SkippedArchive(name, layer + 1, info.file_size, skip.reason)
                    )
                    continue
                self.expanded.append(ExpandedArchive(name, layer + 1))
                result.members.append(self.expand(child, name + "/", layer + 1))
        return result

    def _open(
        self, source: zipfile.ZipFile, member: zipfile.ZipInfo, name: str
    ) -> Path:
        """Transcode one inner archive into its own workspace, or raise _Skip."""
        size = member.file_size
        archive = archive_formats.named_format(member.filename)
        assert archive is not None
        with ExitStack() as owned:
            try:
                with self.workspace(max(size, 1)) as raw_directory:
                    raw = raw_directory / "inner"
                    self._extract(source, member, raw)
                    plan = archive_formats.plan_zip(
                        raw,
                        archive,
                        limits=self.limits.archive,
                        keep=lambda _name: True,
                        on_chunk=self.on_chunk,
                    )
                    self._admit(plan, size)
                    try:
                        directory = owned.enter_context(self.workspace(plan.zip_bytes))
                        output = directory / "archive.zip"
                        archive_formats.transcode_to_zip(
                            raw,
                            archive,
                            output,
                            limits=self.limits.archive,
                            keep=lambda _name: True,
                            on_chunk=self.on_chunk,
                        )
                        self._claim_names(output, name)
                    except BaseException:
                        self.files -= plan.files
                        self.inflated -= plan.inflated_bytes
                        raise
            except ArchivePolicyError as exc:
                raise _Skip(skip_reason(exc)) from exc
            # The transcoded ZIP stays until the view is assembled.
            self.stack.enter_context(owned.pop_all())
        return output

    def _extract(
        self, source: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path
    ) -> None:
        if member.flag_bits & _ZIP_ENCRYPTED:
            raise ArchivePolicyError("archive_encrypted")
        written = 0
        try:
            with source.open(member) as data, target.open("wb") as output:
                while chunk := data.read(_CHUNK):
                    self.on_chunk()
                    written += len(chunk)
                    if written > member.file_size:
                        raise ArchivePolicyError("archive_entry_too_large")
                    output.write(chunk)
        except (zipfile.BadZipFile, NotImplementedError, zlib.error, EOFError) as exc:
            raise ArchivePolicyError("archive_invalid") from exc
        if written != member.file_size:
            raise ArchivePolicyError("archive_invalid")

    def _admit(self, plan: archive_formats.ZipPlan, compressed: int) -> None:
        """Charge an inner archive to every opened layer's shared limits."""
        if (
            plan.inflated_bytes > RATIO_FLOOR_BYTES
            and plan.inflated_bytes > self.limits.compression_ratio * max(compressed, 1)
        ):
            raise _Skip(ArchiveSkipReason.COMPRESSION_RATIO)
        if self.files + plan.files > self.limits.archive.max_entries:
            raise _Skip(ArchiveSkipReason.TOO_MANY_ENTRIES)
        if self.inflated + plan.inflated_bytes > self.limits.archive.max_total_bytes:
            raise _Skip(ArchiveSkipReason.TOO_LARGE)
        self.files += plan.files
        self.inflated += plan.inflated_bytes

    def _claim_names(self, output: Path, folder: str) -> None:
        """Refuse an inner archive whose full paths break the view's path limits."""
        limits = self.limits.archive
        with zipfile.ZipFile(output) as archive:
            full = [
                unicodedata.normalize(
                    "NFC", f"{folder}/{info.filename.replace(chr(92), '/')}"
                )
                for info in archive.infolist()
            ]
        folded = [name.casefold() for name in full]
        for name in full:
            if len(name.encode("utf-8")) > limits.max_path_bytes or (
                len(PurePosixPath(name).parts) > limits.max_depth + 1
            ):
                raise ArchivePolicyError("archive_path_too_deep")
        if len(set(folded)) != len(folded) or not self.names.isdisjoint(folded):
            raise ArchivePolicyError("archive_duplicate_entry")
        self.names.update(folded)


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name.replace("\\", "/")).casefold()


@contextmanager
def nested_view(
    outer: Path,
    *,
    limits: NestedLimits,
    workspace: Workspace,
    on_chunk: Callable[[], None],
) -> Iterator[ArchiveView]:
    """The ZIP view of *outer* (layer 1) with its inner archives opened.

    *outer* is refused as a whole, as review has always done, when it breaks
    the archive limits itself. Without an inner archive to open, the view is
    *outer* itself, byte for byte, so skipped archives are still files in it;
    callers list them from ``skipped``, never as entries.
    """
    entries = inspect_archive(
        outer,
        limits=limits.archive,
        file_types={},
        image_suffixes=frozenset(),
        include_unsupported=True,
    )
    if not any(archive_name(entry.name) for entry in entries):
        yield ArchiveView(outer, (), ())
        return
    with ExitStack() as stack:
        expansion = _Expansion(
            limits=limits,
            workspace=workspace,
            on_chunk=on_chunk,
            stack=stack,
            files=len(entries),
            inflated=sum(entry.size_bytes for entry in entries),
            names={_fold(entry.name) for entry in entries},
        )
        root = expansion.expand(outer, "", 1)
        expanded = tuple(expansion.expanded)
        skipped = tuple(expansion.skipped)
        if not expanded:
            yield ArchiveView(outer, expanded, skipped)
            return
        planned = archive_formats.STORED_DIRECTORY_BYTES + root.stored_bytes
        with workspace(planned) as directory:
            view = directory / "archive.zip"
            with archive_formats.stored_zip(view, on_chunk) as output:
                root.write_to(output)
            stack.close()
            yield ArchiveView(view, expanded, skipped)
