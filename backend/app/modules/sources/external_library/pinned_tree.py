"""One traversal of a mounted root, and files reopened exactly as it saw them.

A listing becomes catalog truth, so the files a scan reads must be the ones it
listed: a directory swapped for a symlink, or a file saved over after the
walk, is refused rather than followed.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from app.db.models import SUFFIX_TO_FILE_TYPE
from app.modules.storage.root_markers import read_root_marker_fd

from .. import source_archives
from ..root_binding import ExternalRootBindingError

_DIRECTORY_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
)


@dataclass(frozen=True)
class PinnedFile:
    path: str
    name: str
    parent: tuple[str, ...]
    size: int
    mtime: float
    ctime_ns: int
    device: int
    inode: int

    @property
    def key(self) -> str:
        """The file's path below the source's root, as the catalog keys it."""
        return "/".join((*self.parent, self.name))

    def matches_file(self, info: os.stat_result) -> bool:
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_dev == self.device
            and info.st_ino == self.inode
            and info.st_size == self.size
        )


@dataclass
class PinnedTree:
    """One traversal of a mounted root, anchored to the root's descriptor.

    Only the root descriptor stays open for the scan. A file is reopened
    component by component from it with ``O_NOFOLLOW``, and every directory
    on the way must still be the one the traversal saw (device and inode),
    so a directory swapped for a symlink or another directory after the walk
    is refused instead of followed. Holding one descriptor per directory
    would exhaust ``RLIMIT_NOFILE`` on a large tree.

    ``archives`` holds the archive files, when the source lists them.
    """

    root_fd: int
    root_device: int
    root_inode: int
    root_path: Path
    files: dict[str, PinnedFile] = field(default_factory=dict)
    archives: dict[str, PinnedFile] = field(default_factory=dict)
    directories: dict[tuple[str, ...], tuple[int, int]] = field(default_factory=dict)
    _parent: tuple[tuple[str, ...], int] | None = None

    def parent_fd(self, parent: tuple[str, ...], *, fresh: bool = False) -> int:
        """A descriptor for the walked directory ``parent`` (cached: one)."""
        if fresh:
            self._release_parent()
            self.assert_root_unchanged(self.root_path)
        if not parent:
            return self.root_fd
        if self._parent is not None and self._parent[0] == parent:
            return self._parent[1]
        self._release_parent()
        fd = self.root_fd
        try:
            for depth in range(1, len(parent) + 1):
                child = os.open(parent[depth - 1], _DIRECTORY_FLAGS, dir_fd=fd)
                if fd != self.root_fd:
                    os.close(fd)
                fd = child
                info = os.fstat(fd)
                if self.directories.get(parent[:depth]) != (info.st_dev, info.st_ino):
                    raise ExternalRootBindingError("mismatch", "external_file_changed")
        except BaseException:
            if fd != self.root_fd:
                os.close(fd)
            raise
        self._parent = (parent, fd)
        return fd

    def _release_parent(self) -> None:
        if self._parent is not None:
            os.close(self._parent[1])
            self._parent = None

    def current_file(self, entry: PinnedFile) -> PinnedFile | None:
        """Check the name again from the root, never through a detached parent."""
        try:
            info = os.stat(
                entry.name,
                dir_fd=self.parent_fd(entry.parent, fresh=True),
                follow_symlinks=False,
            )
        except OSError, ExternalRootBindingError:
            return None
        if not entry.matches_file(info):
            return None
        return replace(entry, mtime=info.st_mtime, ctime_ns=info.st_ctime_ns)

    def verify_file(self, entry: PinnedFile) -> None:
        if self.current_file(entry) != entry:
            raise ExternalRootBindingError("mismatch", "external_file_changed")

    def assert_root_unchanged(self, root: Path) -> None:
        """Refuse a root path that no longer names the directory walked.

        A share that drops and remounts, or another directory renamed into
        the root's path, gets a different device or inode. The scan then
        stops before its listing becomes catalog truth.
        """
        try:
            info = os.stat(root, follow_symlinks=False)
        except OSError as exc:
            raise ExternalRootBindingError(
                "mismatch", "root_changed_during_scan"
            ) from exc
        if (info.st_dev, info.st_ino) != (self.root_device, self.root_inode):
            raise ExternalRootBindingError("mismatch", "root_changed_during_scan")

    def close(self) -> None:
        self._release_parent()
        if self.root_fd >= 0:
            os.close(self.root_fd)
            self.root_fd = -1


def walk_pinned(
    root: Path,
    scope: tuple[str, ...] = (),
    *,
    expected_marker: dict[str, object] | None = None,
    archives: bool = False,
) -> PinnedTree:
    """List the supported regular files under ``root/scope`` in one traversal.

    With ``archives``, archive files (by name) are listed beside them.

    Symlinks are never followed, so a source cannot escape its root. Any
    listing or stat error aborts the traversal: a skipped directory would
    make every file in it look deleted. ``expected_marker`` (write-back
    sources) must match the marker read through the same root descriptor.
    The returned paths keep the configured spelling.
    """
    root_fd = os.open(root, _DIRECTORY_FLAGS)
    info = os.fstat(root_fd)
    tree = PinnedTree(root_fd, info.st_dev, info.st_ino, root)
    tree.directories[()] = (info.st_dev, info.st_ino)
    opened: list[int] = []
    try:
        if expected_marker is not None:
            if read_root_marker_fd(root_fd) != expected_marker:
                raise ExternalRootBindingError("mismatch", "root_marker_mismatch")

        def visit(directory_fd: int, directory: str, parts: tuple[str, ...]) -> None:
            with os.scandir(directory_fd) as entries:
                for entry in entries:
                    name = entry.name
                    if entry.is_symlink():
                        continue
                    path = os.path.join(directory, name)
                    if entry.is_dir(follow_symlinks=False):
                        child_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=directory_fd)
                        try:
                            child = os.fstat(child_fd)
                            child_parts = (*parts, name)
                            tree.directories[child_parts] = (
                                child.st_dev,
                                child.st_ino,
                            )
                            visit(child_fd, path, child_parts)
                        finally:
                            os.close(child_fd)
                        continue
                    suffix = os.path.splitext(name)[1].lower()
                    supported = suffix in SUFFIX_TO_FILE_TYPE
                    if not supported and not (
                        archives and source_archives.archive_format(name) is not None
                    ):
                        continue
                    stat_result = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(stat_result.st_mode):
                        continue
                    listing = tree.files if supported else tree.archives
                    listing[path] = PinnedFile(
                        path=path,
                        name=name,
                        parent=parts,
                        size=stat_result.st_size,
                        mtime=stat_result.st_mtime,
                        ctime_ns=stat_result.st_ctime_ns,
                        device=stat_result.st_dev,
                        inode=stat_result.st_ino,
                    )

        directory_fd = root_fd
        for depth, part in enumerate(scope, start=1):
            directory_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory_fd)
            opened.append(directory_fd)
            scoped = os.fstat(directory_fd)
            tree.directories[scope[:depth]] = (scoped.st_dev, scoped.st_ino)
        visit(directory_fd, str(root.joinpath(*scope)), scope)
        return tree
    except BaseException:
        tree.close()
        raise
    finally:
        for fd in opened:
            os.close(fd)


def _descriptor_path(fd: int) -> Path:
    """A path that reopens exactly the pinned descriptor ``fd``.

    ``/proc/<pid>/fd`` on Linux, which a helper process (an archive
    extractor) can open too; ``/dev/fd`` elsewhere (macOS), where opening it
    duplicates the same open file.
    """
    proc = Path(f"/proc/{os.getpid()}/fd/{fd}")
    return proc if proc.parent.is_dir() else Path(f"/dev/fd/{fd}")


@contextmanager
def open_pinned_file(
    tree: PinnedTree, entry: PinnedFile, *, fresh: bool = False
) -> Generator[Path]:
    """Pin the walked file, refusing one that changed; yields a path to it."""
    fd = os.open(
        entry.name,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
        dir_fd=tree.parent_fd(entry.parent, fresh=fresh),
    )
    try:
        stat_result = os.fstat(fd)
        if (
            not entry.matches_file(stat_result)
            or stat_result.st_mtime != entry.mtime
            or (fresh and stat_result.st_ctime_ns != entry.ctime_ns)
        ):
            raise ExternalRootBindingError("mismatch", "external_file_changed")
        yield _descriptor_path(fd)
    finally:
        os.close(fd)
