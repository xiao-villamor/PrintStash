"""Local filesystem adapter with enrolled-root and exact-object identity checks."""

from __future__ import annotations

import hashlib
import json
import os
import stat as stat_module
import tempfile
import uuid
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Callable, Collection, Iterator

from printstash_core.files import (
    LINK_UNAVAILABLE_ERRNOS,
    PublicationStrategy,
    publish_staged_file,
)

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.modules.storage.storage_identity import StorageTargetIdentity
from app.runtime.maintenance import guarded_storage_destruction

from .contracts import (
    _DIRECT_ADAPTER_IDENTITY,
    ByteSource,
    CapacityReliability,
    CreationReceipt,
    LocalRootProbe,
    LocalRootRole,
    ObjectIdentity,
    StorageBackend,
    StorageCapabilities,
    StorageCapacity,
    StorageCollisionError,
    StorageConfigurationError,
    StorageObjectInfo,
    StorageWriteState,
    local_generation_token,
)
from .io import _copy_stream_create_only, fsync_directory
from .probes import probe_local_root

logger = get_logger(__name__)

# link(2) cannot place the staged file, but a copy can: the destination is on
# another mount, the filesystem has no hard links, or the inode is at its limit.
_LINK_UNAVAILABLE = LINK_UNAVAILABLE_ERRNOS
_CREATE_PREFIX = ".printstash-create-"
_SHARED_DIRECTORY_DEPTH = 64


def _stage_stream(src: ByteSource, out: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    written = 0
    while chunk := src.read(1024 * 1024):
        out.write(chunk)
        digest.update(chunk)
        written += len(chunk)
    out.flush()
    os.fsync(out.fileno())
    return written, digest.hexdigest()


def _descriptor_digest(fd: int) -> str:
    digest = hashlib.sha256()
    while chunk := os.read(fd, 1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def _identity(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_size


def _read_proof(
    path: Path, expected_size: int, *, receipt: CreationReceipt | None = None
) -> tuple[os.stat_result, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise StorageCollisionError("legacy_storage_object_unavailable") from exc
    try:
        before = os.fstat(fd)
        if not stat_module.S_ISREG(before.st_mode) or before.st_size != expected_size:
            raise StorageCollisionError("legacy_storage_content_mismatch")
        if receipt is not None and (
            before.st_dev != receipt.device
            or before.st_ino != receipt.inode
            or (path == Path(receipt.key) and before.st_ctime_ns != receipt.ctime_ns)
        ):
            raise StorageCollisionError("legacy_storage_object_changed")
        digest = _descriptor_digest(fd)
        after = os.fstat(fd)
        try:
            current = path.stat(follow_symlinks=False)
        except OSError as exc:
            raise StorageCollisionError("legacy_storage_object_changed") from exc
        if not (_identity(before) == _identity(after) == _identity(current)):
            raise StorageCollisionError("legacy_storage_object_changed")
        return after, digest
    finally:
        os.close(fd)


def _open_linkable(src: Path) -> int | None:
    """Open a staged regular file for linking and make it private.

    The caller holds the descriptor until the link is verified: an open inode
    cannot be freed, so its number cannot be handed to a file swapped in at the
    staged path (ext4 reuses a freed number at once, which would let an
    inode-number comparison accept the swap). A linked object keeps its inode's
    mode while a copied or created one is published 0600, so the inode is
    narrowed first. ``None`` (a symlink, a missing file, one this process cannot
    re-mode) leaves the copy path.
    """
    try:
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        if stat_module.S_ISREG(os.fstat(fd).st_mode):
            os.fchmod(fd, 0o600)
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _withdraw_link(
    parent_fd: int, name: str, expected: os.stat_result, dest: Path
) -> None:
    """Remove a name this publication just linked, only while it is still ours."""
    current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino):
        raise StorageCollisionError(str(dest))
    os.unlink(name, dir_fd=parent_fd)


class _RootIdentityChanged(StorageConfigurationError):
    """The root's device/inode disagreed between checks while it was pinned."""


class LocalStorageBackend(StorageBackend):
    backend_name = "local"
    provider_id = "local"
    transport = "local"
    _BINDING_FILENAME = ".printstash-storage-root.json"
    _BINDING_FORMAT = 1

    @property
    def storage_target(self) -> StorageTargetIdentity:
        return StorageTargetIdentity(
            transport="local", endpoint=self._installation_identity()
        )

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        thumb_dir: Path | None = None,
        backup_dir: Path | None = None,
        external_roots: tuple[Path, ...] = (),
        external_root_bindings: dict[Path, dict[str, object]] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir if data_dir is not None else settings.data_dir)
        self.thumb_dir = Path(
            thumb_dir if thumb_dir is not None else settings.thumb_dir
        )
        self.backup_dir = Path(
            backup_dir if backup_dir is not None else settings.backup_dir
        )
        self._identity = self._resolve_installation_identity()
        self._capabilities = StorageCapabilities(
            conditional_create=True,
            object_identity=ObjectIdentity.INODE,
            verified_delete=True,
            conditional_replace=True,
            namespace_ownership=True,
            direct_path=True,
        )
        self._probe_diagnostics: dict[str, object] = {"probed": False}
        self._external_roots = tuple(
            Path(root).expanduser().resolve(strict=False) for root in external_roots
        )
        self._external_root_bindings = {
            Path(root).expanduser().resolve(strict=False): payload
            for root, payload in (external_root_bindings or {}).items()
        }
        self._roots_ready = True
        self.recovery_mode = False
        self._publication_roots: tuple[LocalRootProbe, ...] = ()
        self._startup_checked = False
        self._root_binding_diagnostics: dict[str, object] = {}

    def _publication_strategy(self, dest: Path) -> PublicationStrategy:
        for root in self._publication_roots:
            if (
                dest.absolute().is_relative_to(Path(root.path).absolute())
                and not root.hardlink
            ):
                return PublicationStrategy.COPY
        return PublicationStrategy.AUTO

    def _installation_identity(self) -> str:
        return self._identity

    @staticmethod
    def _resolve_installation_identity() -> str:
        configured = str(getattr(settings, "storage_identity", "") or "").strip()
        if len(configured) == 64 and all(
            char in "0123456789abcdefABCDEF" for char in configured
        ):
            return configured.lower()
        # Direct adapter users (migration tooling and isolated tests) have no
        # SystemConfig session to persist through. Keep a random process-local
        # identity there; production composition persists a valid
        # ``storage_identity`` before constructing the backend.  An invalid
        # configured value deliberately falls back to a different identity so
        # existing sentinels fail closed instead of binding to malformed data.
        return _DIRECT_ADAPTER_IDENTITY

    def _bind_root(self, role: str, root: Path) -> bool:
        """Validate the durable marker for an existing managed root.

        Marker creation is deliberately separate: startup must never turn a
        missing mount into an empty shadow directory.  Legacy adoption uses
        :func:`enroll_legacy_local_root` with explicit DB evidence (or an
        administrator's explicit recovery confirmation).
        """
        marker = root / self._BINDING_FILENAME
        expected = {
            "format": self._BINDING_FORMAT,
            "installation": self._installation_identity(),
            "role": role,
        }
        try:
            raw = marker.read_text(encoding="utf-8")
            actual = json.loads(raw)
            # Markerless and pre-format roots are handled only by the explicit
            # legacy enrollment path, which proves DB-referenced bytes before
            # writing a format-1 binding. Mutation paths never auto-adopt them.
            if (
                not isinstance(actual, dict)
                or type(actual.get("format")) is not int
                or actual != expected
            ):
                self._root_binding_diagnostics[role] = "binding_mismatch"
                return False
            self._root_binding_diagnostics.pop(role, None)
            return True
        except FileNotFoundError:
            self._root_binding_diagnostics[role] = "binding_missing"
            return False
        except OSError, ValueError, TypeError:
            self._root_binding_diagnostics[role] = "binding_invalid"
            return False

    _probe_root = staticmethod(probe_local_root)

    def _assert_no_managed_escape(self, path: Path) -> None:
        """Reject a key lexically inside a managed root that resolves outside it."""
        lexical = path.expanduser().absolute()
        roots = [self.data_dir, self.thumb_dir, *self._external_roots]
        backup_root = self.backup_dir
        if backup_root is not None:
            roots.append(backup_root)
        for configured_root in roots:
            lexical_root = Path(configured_root).expanduser().absolute()
            if lexical == lexical_root or lexical.is_relative_to(lexical_root):
                if not lexical_root.is_dir():
                    # A missing bind mount must never be replaced by a directory
                    # created by the application.  Otherwise a container restart
                    # can successfully write into its own writable layer while
                    # the real vault is still unmounted.
                    raise StorageConfigurationError("storage_root_unavailable")
                resolved_root = lexical_root.resolve(strict=False)
                resolved = lexical.resolve(strict=False)
                if resolved != resolved_root and not resolved.is_relative_to(
                    resolved_root
                ):
                    raise StorageCollisionError("managed_storage_symlink_escape")
                return

    def _assert_root_binding_for(self, path: Path, *, mutation: bool = True) -> None:
        """Revalidate the configured root immediately before a local mutation.

        Startup probes are only a snapshot. A mount can disappear or its
        sentinel can be replaced while the process is running, so every
        mutating operation must recheck the binding before creating a parent,
        opening a destination, or quarantining an object.
        """
        lexical = path.expanduser().absolute()
        roots = (("data", Path(self.data_dir)), ("thumb", Path(self.thumb_dir)))
        for role, configured_root in roots:
            root = configured_root.expanduser().absolute()
            if lexical != root and not lexical.is_relative_to(root):
                continue
            if not root.is_dir():
                raise StorageConfigurationError("storage_root_unavailable")
            resolved_root = root.resolve(strict=False)
            resolved = lexical.resolve(strict=False)
            if resolved != resolved_root and not resolved.is_relative_to(resolved_root):
                raise StorageCollisionError("managed_storage_symlink_escape")
            if mutation and not self._bind_root(role, root):
                raise StorageConfigurationError("storage_root_unavailable")
            return

    def _open_pinned_parent(self, path: Path) -> tuple[int, int, str, Path, str] | None:
        """Open a managed destination through a pinned root directory fd.

        Absolute path operations can silently switch to a replacement mount
        after validation.  Walking descendants with ``*at`` operations keeps a
        publication on the root that was validated, and the caller compares the
        root identity again before reporting success.
        """
        lexical = path.expanduser().absolute()
        roots = [
            ("data", Path(self.data_dir)),
            ("thumb", Path(self.thumb_dir)),
            *(("external", root) for root in self._external_roots),
        ]
        for role, configured_root in roots:
            root = configured_root.expanduser().absolute()
            if lexical == root or not lexical.is_relative_to(root):
                continue
            try:
                return self._pin_root(role, root, lexical)
            except _RootIdentityChanged:
                # Network and automounted filesystems can briefly report a
                # different identity for the same root while they reconnect
                # (#210). No file has been published yet, so pin once more from
                # scratch: a root that was really replaced is still validated
                # like any later request, and a second disagreement fails.
                logger.warning(
                    "storage root identity changed while pinning; retrying once",
                    extra={"root": str(root), "role": role},
                )
                return self._pin_root(role, root, lexical)
        return None

    def _pin_root(
        self, role: str, root: Path, lexical: Path
    ) -> tuple[int, int, str, Path, str]:
        """Pin *root* and walk to *lexical*'s parent, validating identity once."""
        # This check must precede opening/creating any descendant.  The
        # descriptor below then pins the validated root for the rest of
        # the publication, even if the pathname is concurrently remounted.
        if role == "external":
            if not root.is_dir():
                raise StorageConfigurationError("storage_root_unavailable")
            resolved = lexical.resolve(strict=False)
            if resolved != root.resolve(strict=False) and not resolved.is_relative_to(
                root.resolve(strict=False)
            ):
                raise StorageCollisionError("managed_storage_symlink_escape")
        else:
            self._assert_root_binding_for(lexical)
        root_path_stat = os.stat(root, follow_symlinks=False)
        root_fd = os.open(
            root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        parent_fd = os.dup(root_fd)
        try:
            if role == "external":
                self._assert_external_binding_pinned(root_fd, root)
            relative = lexical.relative_to(root)
            parts = relative.parts
            if not parts:
                raise StorageConfigurationError("storage_destination_invalid")
            for part in parts[:-1]:
                if role == "external":
                    if not root.is_dir():
                        raise StorageConfigurationError("storage_root_unavailable")
                else:
                    self._assert_root_binding_for(lexical)
                try:
                    os.mkdir(part, mode=0o755, dir_fd=parent_fd)
                except FileExistsError:
                    pass
                child_fd = os.open(
                    part,
                    os.O_RDONLY
                    | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=parent_fd,
                )
                os.close(parent_fd)
                parent_fd = child_fd
            root_stat = os.fstat(root_fd)
            current_root = os.stat(root, follow_symlinks=False)
            if (
                root_path_stat.st_dev != root_stat.st_dev
                or root_path_stat.st_ino != root_stat.st_ino
                or root_stat.st_dev != current_root.st_dev
                or root_stat.st_ino != current_root.st_ino
            ):
                raise _RootIdentityChanged("storage_root_changed")
            if role != "external" and not self._bind_root(role, root):
                raise StorageConfigurationError("storage_root_changed")
            if role == "external":
                self._assert_external_binding_pinned(root_fd, root)
            return root_fd, parent_fd, parts[-1], root, role
        except Exception:
            os.close(parent_fd)
            os.close(root_fd)
            raise

    def _assert_external_binding_pinned(self, root_fd: int, root: Path) -> None:
        """Verify an external marker through the already-pinned root fd."""
        expected = self._external_root_bindings.get(root)
        if expected is None:
            return
        try:
            # Keep one strict parser for API state, enrollment, and the
            # descriptor-pinned publication seam.
            from app.modules.storage.root_markers import read_root_marker_fd

            actual = read_root_marker_fd(root_fd)
        except (FileNotFoundError, OSError, UnicodeError, ValueError, TypeError) as exc:
            raise StorageConfigurationError("external_root_binding_changed") from exc
        if actual != expected:
            raise StorageConfigurationError("external_root_binding_changed")

    @staticmethod
    def _assert_pinned_root_current(root_fd: int, root: Path) -> None:
        pinned = os.fstat(root_fd)
        current = os.stat(root, follow_symlinks=False)
        if pinned.st_dev != current.st_dev or pinned.st_ino != current.st_ino:
            raise StorageConfigurationError("storage_root_changed")

    def _namespace_roots(self) -> list[tuple[str, Path]]:
        roots: list[tuple[str, Path]] = [
            ("data", self.data_dir),
            ("thumb", self.thumb_dir),
        ]
        backup_root = self.backup_dir
        if backup_root is not None:
            roots.append(("backup", backup_root))
        roots.extend((f"external:{root}", root) for root in self._external_roots)
        return roots

    def _owned_namespace(self, path: Path) -> str | None:
        resolved = path.resolve(strict=False)
        for role, configured_root in self._namespace_roots():
            root = Path(configured_root).resolve(strict=False)
            if resolved == root or resolved.is_relative_to(root):
                return f"{role}:{root}"
        return None

    def namespace_for(self, key: str) -> str:
        namespace = self._owned_namespace(Path(key))
        if namespace is None:
            raise StorageCollisionError("storage_key_outside_managed_root")
        return namespace

    def namespace_resolver(self) -> Callable[[str], str]:
        """Resolve each root and directory once, and only the last name per key.

        The last name is still looked up every time: a link there can leave the
        managed root while its directory does not. A key nested past
        ``_SHARED_DIRECTORY_DEPTH`` is resolved whole instead of by recursion.
        """
        roots = [(role, str(root)) for role, root in self._namespace_roots()]

        @lru_cache(maxsize=None)
        def root_namespace(role: str, configured: str) -> tuple[str, str, str]:
            root = os.path.realpath(configured)
            return f"{role}:{root}", root, os.path.join(root, "")

        def resolve(path: str) -> str:
            parent, name = os.path.split(path)
            if (
                name in {"", ".", ".."}
                or path.count(os.sep) > _SHARED_DIRECTORY_DEPTH
                or os.path.islink(path)
            ):
                return os.path.realpath(path)
            return os.path.join(directory(parent), name)

        directory = lru_cache(maxsize=1024)(resolve)

        def namespace_for(key: str) -> str:
            resolved = resolve(key)
            for role, configured in roots:
                namespace, root, prefix = root_namespace(role, configured)
                if resolved == root or resolved.startswith(prefix):
                    return namespace
            raise StorageCollisionError("storage_key_outside_managed_root")

        return namespace_for

    def validate_restore_key(self, key: str) -> None:
        path = self.direct_path(key)
        if path is None:
            raise StorageConfigurationError("local_restore_key_not_a_path")
        target = path.resolve(strict=False)
        roots = (
            Path(self.data_dir).resolve(strict=False),
            Path(self.thumb_dir).resolve(strict=False),
            Path(self.backup_dir).resolve(strict=False),
            *self._external_roots,
        )
        if not any(target != root and target.is_relative_to(root) for root in roots):
            raise StorageConfigurationError("backup_restore_key_outside_storage")

    @guarded_storage_destruction
    def reclaim_unverified(
        self,
        key: str,
        *,
        expected_size: int,
        expected_etag: str | None,
        expected_sha256: str | None = None,
        expected_version_id: str | None = None,
    ) -> bool:
        del expected_version_id
        path = Path(key)
        self._assert_root_binding_for(path)
        self.namespace_for(key)
        info = self.object_info(key)
        if info is None:
            return True
        if info.size != expected_size:
            return False
        if expected_etag is not None and info.etag != expected_etag:
            return False

        # Rename the selected directory entry into a private same-directory
        # quarantine.  Unlike stat-then-unlink (or a hardlink followed by
        # unlink), rename(2) selects one directory entry atomically.  A writer
        # that wins the path race can only create a new entry at ``path``; it
        # cannot cause us to unlink that replacement.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            return True
        try:
            before = os.fstat(fd)
            if before.st_size != expected_size or not stat_module.S_ISREG(
                before.st_mode
            ):
                return False
            digest = hashlib.sha256()
            while chunk := os.read(fd, 1024 * 1024):
                digest.update(chunk)
            after = os.fstat(fd)
        finally:
            os.close(fd)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_ctime_ns != after.st_ctime_ns
            or before.st_size != after.st_size
        ):
            return False
        if (
            expected_sha256 is not None
            and digest.hexdigest() != expected_sha256.lower()
        ):
            return False

        self._assert_root_binding_for(path)
        quarantine = path.parent / f".printstash-reclaim-{uuid.uuid4().hex}"
        parent_fd = os.open(
            path.parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        quarantine_created = False
        try:
            # Reserve the quarantine name without ever replacing an existing
            # entry.  The empty placeholder is the only entry we permit
            # os.replace to overwrite.
            quarantine_fd = os.open(
                quarantine.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=parent_fd,
            )
            os.close(quarantine_fd)
            quarantine_created = True
            os.rename(
                path.name,
                quarantine.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
        except FileNotFoundError:
            if quarantine_created:
                os.unlink(quarantine.name, dir_fd=parent_fd)
            return True
        except OSError:
            if quarantine_created:
                try:
                    os.unlink(quarantine.name, dir_fd=parent_fd)
                except OSError:
                    pass
            return False
        try:

            def restore_mismatched_quarantine() -> None:
                """Restore moved bytes only when the destination is vacant."""
                nonlocal quarantine_created
                try:
                    method = publish_staged_file(
                        Path(quarantine.name),
                        Path(path.name),
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                    )
                except FileExistsError:
                    # A concurrent writer owns the destination. Preserve both
                    # entries for reconciliation rather than replacing it.
                    return
                except OSError:
                    return
                if method is PublicationStrategy.COPY:
                    return
                try:
                    os.unlink(quarantine.name, dir_fd=parent_fd)
                    quarantine_created = False
                except OSError:
                    logger.warning(
                        "local reclaim quarantine restore cleanup failed",
                        extra={"destination": str(path), "quarantine": str(quarantine)},
                    )

            # The root binding may have changed while the rename was in
            # flight.  Preserve the moved bytes if so; never report a delete
            # from an unproven mount.
            self._assert_root_binding_for(path)
            quarantined = os.stat(
                quarantine.name, dir_fd=parent_fd, follow_symlinks=False
            )
            if (
                quarantined.st_dev != before.st_dev
                or quarantined.st_ino != before.st_ino
                or quarantined.st_size != before.st_size
            ):
                logger.warning(
                    "local reclaim quarantine identity mismatch",
                    extra={"destination": str(path), "quarantine": str(quarantine)},
                )
                restore_mismatched_quarantine()
                return False
            # Re-read and hash the quarantined inode itself.  A replacement
            # moved by a pathname race must remain retained, not be mistaken
            # for the originally verified object.
            quarantine_read_fd = os.open(
                quarantine.name,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent_fd,
            )
            with os.fdopen(quarantine_read_fd, "rb") as quarantined_file:
                digest = hashlib.sha256()
                while chunk := quarantined_file.read(1024 * 1024):
                    digest.update(chunk)
            if (
                expected_sha256 is not None
                and digest.hexdigest() != expected_sha256.lower()
            ):
                restore_mismatched_quarantine()
                return False
            os.unlink(quarantine.name, dir_fd=parent_fd)
            quarantine_created = False
            os.fsync(parent_fd)
            return True
        finally:
            # If verification or fsync failed, retain the quarantined bytes
            # for a later operator/reconciliation pass.  The original path is
            # intentionally never unlinked after the atomic rename.
            if quarantine_created:
                logger.warning(
                    "local reclaim quarantine retained for reconciliation",
                    extra={"destination": str(path), "quarantine": str(quarantine)},
                )
            os.close(parent_fd)

    def reclaim_guarded(
        self, receipt: CreationReceipt, *, expected_sha256: str
    ) -> bool:
        """Use the local quarantine even when long-lived inode proofs are unstable."""
        if (
            receipt.backend != self.backend_name
            or self.namespace_for(receipt.key) != receipt.namespace
        ):
            return False
        return self.reclaim_unverified(
            receipt.key,
            expected_size=receipt.size,
            expected_etag=receipt.etag,
            expected_sha256=expected_sha256,
        )

    def direct_path(self, key: str) -> Path | None:
        return Path(key)

    def blob_key(self, slug: str, version: int, filename: str) -> str:
        return str(self.data_dir / slug / f"v{version}" / filename)

    def thumbnail_key(self, file_id: int) -> str:
        return str(self.thumb_dir / f"{file_id}.webp")

    def source_cover_key(self, provenance_source_id: int) -> str:
        return str(self.thumb_dir / "source-covers" / f"{provenance_source_id}.webp")

    def capture_upload_slot_key(self, slot_id: str) -> str:
        return str(self.data_dir / "capture-slots" / slot_id)

    def legacy_thumbnail_key(self, file_id: int) -> str:
        return str(self.thumb_dir / f"{file_id}.png")

    def stl_cache_key(self, sha256: str) -> str:
        return str(self.thumb_dir / "stl-cache" / f"{sha256}.stl")

    def collection_image_key(self, collection_id: int, name: str) -> str:
        return str(self.thumb_dir / "collection-images" / str(collection_id) / name)

    def document_file_key(self, document_id: int, name: str) -> str:
        return str(self.data_dir / "documents" / str(document_id) / name)

    def document_image_key(self, document_id: int, name: str) -> str:
        return str(self.thumb_dir / "document-images" / str(document_id) / name)

    def model_cover_key(self, model_id: int, name: str) -> str:
        return str(self.thumb_dir / "model-covers" / str(model_id) / name)

    def multipart_model_cover_key(self, multipart_model_id: int, name: str) -> str:
        return str(self.thumb_dir / "multipart-covers" / str(multipart_model_id) / name)

    def exists(self, key: str) -> bool:
        return Path(key).exists()

    def write_stream(self, src: BinaryIO, key: str) -> int:
        return self.create_stream(src, key).size

    def write_bytes(self, data: bytes, key: str) -> int:
        return self.create_bytes(data, key).size

    def _create_stream_pinned(
        self, src: ByteSource, dest: Path
    ) -> CreationReceipt | None:
        """Publish a managed local object through a pinned directory fd.

        ``Path`` validation alone is not sufficient when a mount can be
        replaced while an upload is being staged.  The parent walk and both
        publication primitives below are descriptor-relative, so a pathname
        switch cannot redirect this operation to another root.
        """
        pinned = self._open_pinned_parent(dest)
        if pinned is None:
            return None
        root_fd, parent_fd, dest_name, root, role = pinned
        temp_name = f"{_CREATE_PREFIX}{uuid.uuid4().hex}"
        temp_created = False
        try:
            temp_fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=parent_fd,
            )
            temp_created = True
            with os.fdopen(temp_fd, "wb") as staged:
                written, digest = _stage_stream(src, staged)

            # Check both the durable marker and the directory identity just
            # before publication.  The final check below handles a remount or
            # marker replacement that occurs during the publication syscall.
            self._assert_root_binding_for(dest)
            self._assert_pinned_root_current(root_fd, root)
            if role == "external":
                self._assert_external_binding_pinned(root_fd, root)
            try:
                method = publish_staged_file(
                    Path(temp_name),
                    Path(dest_name),
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                    strategy=self._publication_strategy(dest),
                )
            except FileExistsError as exc:
                raise StorageCollisionError(str(dest)) from exc
            verified_identity = method is PublicationStrategy.LINK
            os.unlink(temp_name, dir_fd=parent_fd)
            temp_created = False
            os.fsync(parent_fd)
            self._assert_pinned_root_current(root_fd, root)
            if role == "external":
                self._assert_external_binding_pinned(root_fd, root)
            if role != "external" and not self._bind_root(role, root):
                raise StorageConfigurationError("storage_root_changed")
            stat_result = os.stat(dest_name, dir_fd=parent_fd, follow_symlinks=False)
            return CreationReceipt(
                key=str(dest),
                size=written,
                token=local_generation_token(digest, *_identity(stat_result))
                if verified_identity
                else uuid.uuid4().hex,
                backend="local",
                namespace=self._owned_namespace(dest)
                or f"external:{dest.parent.resolve(strict=False)}",
                device=stat_result.st_dev if verified_identity else None,
                inode=stat_result.st_ino if verified_identity else None,
                ctime_ns=stat_result.st_ctime_ns if verified_identity else None,
            )
        finally:
            if temp_created:
                try:
                    os.unlink(temp_name, dir_fd=parent_fd)
                except OSError:
                    logger.warning(
                        "storage create temp cleanup failed", extra={"path": str(dest)}
                    )
            os.close(parent_fd)
            os.close(root_fd)

    def create_stream(self, src: ByteSource, key: str) -> CreationReceipt:
        # A remote-compatible subclass may override ``direct_path`` while
        # inheriting this class. Keep it on the generic seam rather than
        # interpreting its opaque key as a local filesystem path.
        if self.direct_path(key) is None:
            return StorageBackend.create_stream(self, src, key)

        if not self.capabilities.conditional_create:
            # A reachable filesystem that cannot prove no-replace publication
            # remains readable but must not accept writes. The setting that
            # acknowledges an unverified provider cannot turn this into a safe
            # mutation path.
            raise StorageConfigurationError("storage_write_unverified")

        dest = Path(key)
        self._assert_root_binding_for(dest)
        pinned_receipt = self._create_stream_pinned(src, dest)
        if pinned_receipt is not None:
            return pinned_receipt
        # On hardlinkless NAS/FUSE mounts, O_EXCL is the only safe create-only
        # primitive available.  It is Guarded (not Verified): the exact inode
        # cannot be proven later for deletion, but concurrent writers can never
        # overwrite one another.
        # Backup archives are application-owned staging/output, not a legacy
        # vault root.  They are created by the backup service immediately
        # before publication and therefore intentionally have no vault
        # binding marker.
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=_CREATE_PREFIX, dir=dest.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as out:
                written, digest = _stage_stream(src, out)
            # Revalidate the mount after staging bytes and immediately before
            # publication. This closes the common split-brain window where a
            # bind mount is replaced while a slow upload is in progress.
            self._assert_root_binding_for(dest)
            try:
                method = publish_staged_file(
                    temp, dest, strategy=self._publication_strategy(dest)
                )
            except FileExistsError as exc:
                raise StorageCollisionError(str(dest)) from exc
            if method is PublicationStrategy.COPY:
                # A directory fsync is best effort for Guarded fallback.  The
                # capability probe advertises the weaker tier explicitly.
                try:
                    fsync_directory(dest.parent)
                except OSError:
                    logger.warning(
                        "guarded local publication directory fsync failed",
                        extra={"path": str(dest)},
                    )
                return CreationReceipt(
                    key=str(dest),
                    size=written,
                    token=uuid.uuid4().hex,
                    backend="local",
                    namespace=self._owned_namespace(dest)
                    or f"external:{dest.parent.resolve(strict=False)}",
                )
            # Dropping the temporary hard link changes ctime/link-count.
            temp.unlink()
            fsync_directory(dest.parent)
            stat = dest.stat(follow_symlinks=False)
            return CreationReceipt(
                key=str(dest),
                size=written,
                token=local_generation_token(digest, *_identity(stat)),
                backend="local",
                namespace=self._owned_namespace(dest)
                or f"external:{dest.parent.resolve(strict=False)}",
                device=stat.st_dev,
                inode=stat.st_ino,
                ctime_ns=stat.st_ctime_ns,
            )
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "storage create temp cleanup failed", extra={"path": str(temp)}
                )

    def discard_interrupted_creates(self, keys: Collection[str]) -> None:
        for folder in {Path(key).parent for key in keys}:
            self._assert_root_binding_for(folder)
            partial = list(folder.glob(f"{_CREATE_PREFIX}*"))
            for temp in partial:
                temp.unlink(missing_ok=True)
            if partial:
                fsync_directory(folder)

    def move_in(
        self, src: Path, dest_key: str, *, expected_sha256: str | None = None
    ) -> CreationReceipt:
        """Publish a staged file by hard link, copying only when no link is possible.

        When staging shares the destination's mount, link(2) turns the staged
        inode into the vault object with no second copy. A staged digest
        keeps publication O(1); otherwise hash the pinned file once. Another mount
        (EXDEV), a filesystem without hard links, or a staged path that is not
        a regular file takes the generic stream copy instead.
        """
        if (
            self.direct_path(dest_key) is None
            or not self.capabilities.conditional_create
        ):
            return super().move_in(src, dest_key)
        dest = Path(dest_key)
        self._assert_root_binding_for(dest)
        if self._publication_strategy(dest) is PublicationStrategy.COPY:
            return super().move_in(src, dest_key)
        if (
            self.staging_probe is not None
            and not self.staging_probe.hardlink
            and src.absolute().is_relative_to(Path(self.staging_probe.path).absolute())
        ):
            return super().move_in(src, dest_key)
        staged_fd = _open_linkable(src)
        if staged_fd is not None:
            try:
                digest = (
                    expected_sha256.lower()
                    if expected_sha256
                    else _descriptor_digest(staged_fd)
                )
                receipt = self._link_in(src, os.fstat(staged_fd), dest, digest)
            finally:
                os.close(staged_fd)
            if receipt is not None:
                return receipt
        # The copy path also reports a missing staged file precisely.
        return super().move_in(src, dest_key)

    def _link_in(
        self, src: Path, staged: os.stat_result, dest: Path, digest: str
    ) -> CreationReceipt | None:
        pinned = self._open_pinned_parent(dest)
        if pinned is not None:
            root_fd, parent_fd, dest_name, root, role = pinned
            opened = (parent_fd, root_fd)

            def revalidate() -> None:
                self._assert_pinned_root_current(root_fd, root)
                if role == "external":
                    self._assert_external_binding_pinned(root_fd, root)
                elif not self._bind_root(role, root):
                    raise StorageConfigurationError("storage_root_changed")

        else:
            # Backup archives and other unmanaged local destinations have no
            # enrolled root to pin; the binding check is a no-op outside one.
            dest.parent.mkdir(parents=True, exist_ok=True)
            parent_fd = os.open(
                dest.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            opened = (parent_fd,)
            dest_name = dest.name

            def revalidate() -> None:
                self._assert_root_binding_for(dest)

        try:
            return self._link_staged(
                src, staged, dest, parent_fd, dest_name, revalidate, digest
            )
        finally:
            for descriptor in opened:
                os.close(descriptor)

    def _link_staged(
        self,
        src: Path,
        staged: os.stat_result,
        dest: Path,
        parent_fd: int,
        dest_name: str,
        revalidate: Callable[[], None],
        digest: str,
    ) -> CreationReceipt | None:
        try:
            publish_staged_file(
                src,
                Path(dest_name),
                dst_dir_fd=parent_fd,
                strategy=PublicationStrategy.LINK,
            )
        except FileExistsError as exc:
            raise StorageCollisionError(str(dest)) from exc
        except OSError as exc:
            if exc.errno in _LINK_UNAVAILABLE:
                return None
            raise
        linked = os.stat(dest_name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat_module.S_ISREG(linked.st_mode) or (
            linked.st_dev,
            linked.st_ino,
        ) != (staged.st_dev, staged.st_ino):
            # The staged path was replaced after it was inspected, so the new
            # name holds an inode nobody hashed. Withdraw it and copy instead.
            _withdraw_link(parent_fd, dest_name, linked, dest)
            return None
        # A root replaced during link(2) fails here while the staged name still
        # holds the bytes, so the import stays retryable.
        revalidate()
        try:
            os.unlink(src)
        except OSError:
            # A surviving staged name would alias the vault object: writing
            # through it would change library bytes, and removing it later
            # would change the ctime this receipt proves. Publish an
            # independent inode instead.
            _withdraw_link(parent_fd, dest_name, linked, dest)
            logger.warning(
                "staged file could not be released after linking; publishing by copy",
                extra={"source": str(src), "destination": str(dest)},
            )
            return None
        os.fsync(parent_fd)
        try:
            fsync_directory(src.parent)
        except OSError:
            logger.warning(
                "staging directory fsync failed after publication",
                extra={"source": str(src)},
            )
        published = os.stat(dest_name, dir_fd=parent_fd, follow_symlinks=False)
        return CreationReceipt(
            key=str(dest),
            size=published.st_size,
            token=local_generation_token(digest, *_identity(published)),
            backend="local",
            namespace=self._owned_namespace(dest)
            or f"external:{dest.parent.resolve(strict=False)}",
            device=published.st_dev,
            inode=published.st_ino,
            ctime_ns=published.st_ctime_ns,
        )

    def _quarantine_owned(self, receipt: CreationReceipt) -> Path | None:
        """Move the current exact inode aside before any unlink or replacement.

        POSIX has no unlink-if-inode-still-matches primitive. A check followed
        by unlink has a TOCTOU window that could remove a newly mounted or
        concurrently replaced path. Renaming into a random same-directory
        quarantine is atomic and non-destructive; only the moved inode is then
        eligible for deletion.
        """
        if not self.creation_matches(receipt):
            return None
        dest = Path(receipt.key)
        self._assert_root_binding_for(dest)
        fd, quarantine_name = tempfile.mkstemp(
            prefix=".printstash-quarantine-", dir=dest.parent
        )
        os.close(fd)
        quarantine = Path(quarantine_name)
        moved = False
        try:
            # The only overwritten inode is the empty placeholder just created
            # by this operation. Whichever inode is at dest is preserved at the
            # quarantine path for a second proof check.
            os.replace(dest, quarantine)
            moved = True
            if self._matches(receipt, quarantine):
                return quarantine

            # The path changed after the first check. Restore without replacing
            # anything that may now occupy the original destination.
            try:
                restored = publish_staged_file(quarantine, dest)
            except FileExistsError as exc:
                logger.critical(
                    "storage quarantine preserved a raced object for recovery",
                    extra={"destination": str(dest), "quarantine": str(quarantine)},
                )
                raise StorageCollisionError(str(dest)) from exc
            if restored is PublicationStrategy.LINK:
                quarantine.unlink()
                moved = False
            else:
                logger.warning(
                    "storage quarantine retained after copy restoration",
                    extra={"quarantine": str(quarantine)},
                )
            return None
        finally:
            if not moved:
                quarantine.unlink(missing_ok=True)

    @guarded_storage_destruction
    def rollback_create(self, receipt: CreationReceipt) -> bool:
        if not self.capabilities.verified_delete:
            logger.warning(
                "storage rollback skipped: local filesystem identity is not stable",
                extra={"key": receipt.key},
            )
            return False
        quarantine = self._quarantine_owned(receipt)
        if quarantine is None:
            logger.warning(
                "storage rollback skipped: destination no longer matches receipt",
                extra={"key": receipt.key},
            )
            return False
        if not self._matches(receipt, quarantine):
            logger.critical(
                "storage quarantine changed before deletion; preserving it",
                extra={"quarantine": str(quarantine)},
            )
            return False
        quarantine.unlink()
        return True

    @guarded_storage_destruction
    def replace_stream(
        self, src: BinaryIO, receipt: CreationReceipt
    ) -> CreationReceipt:
        if not self.capabilities.conditional_replace:
            raise NotImplementedError("atomic_replace_not_supported")
        dest = Path(receipt.key)
        self._assert_root_binding_for(dest)
        fd, temp_name = tempfile.mkstemp(prefix=".printstash-replace-", dir=dest.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as out:
                written, digest = _stage_stream(src, out)
            quarantine = self._quarantine_owned(receipt)
            if quarantine is None:
                raise StorageCollisionError(receipt.key)
            try:
                # Atomic no-replace publication. If another process claims the
                # path after quarantine, both its file and our old owned inode
                # survive; the replacement aborts.
                publish_staged_file(temp, dest, strategy=PublicationStrategy.LINK)
            except FileExistsError as exc:
                logger.critical(
                    "storage replacement collision preserved old quarantine",
                    extra={"destination": str(dest), "quarantine": str(quarantine)},
                )
                raise StorageCollisionError(receipt.key) from exc
            temp.unlink()
            stat_result = dest.stat(follow_symlinks=False)
            replacement_receipt = CreationReceipt(
                key=str(dest),
                size=written,
                token=local_generation_token(digest, *_identity(stat_result)),
                backend="local",
                namespace=receipt.namespace,
                device=stat_result.st_dev,
                inode=stat_result.st_ino,
                ctime_ns=stat_result.st_ctime_ns,
            )
            try:
                if self._matches(receipt, quarantine):
                    quarantine.unlink()
                else:
                    logger.critical(
                        "storage replacement retained changed quarantine",
                        extra={"quarantine": str(quarantine)},
                    )
            except OSError:
                # The new object and receipt are durable. Preserve an uncertain
                # old quarantine rather than failing and orphaning the new one.
                logger.exception(
                    "storage replacement left an owned quarantine",
                    extra={"quarantine": str(quarantine)},
                )
            return replacement_receipt
        finally:
            temp.unlink(missing_ok=True)

    def creation_matches(self, receipt: CreationReceipt) -> bool:
        return self._matches(receipt)

    def _matches(
        self, receipt: CreationReceipt, quarantine: Path | None = None
    ) -> bool:
        """A rename changes ctime. Verify the moved bytes against the original generation."""
        if self.capabilities.object_identity is not ObjectIdentity.INODE:
            return False
        if receipt.backend != "local" or receipt.ctime_ns is None:
            return False
        path = quarantine or Path(receipt.key)
        namespace = self._owned_namespace(path)
        if namespace is None or namespace != receipt.namespace:
            return False
        try:
            _, digest = _read_proof(path, receipt.size, receipt=receipt)
        except OSError:
            return False
        return receipt.proves_local_digest(digest)

    def adopt_existing(
        self, key: str, *, expected_size: int, expected_sha256: str
    ) -> CreationReceipt:
        """Adopt one pre-ledger local Artifact after content + inode proof.

        The open uses ``O_NOFOLLOW`` where available and hashes through the
        descriptor. Check that the path still identifies the open file
        before returning a content-bound receipt.
        """
        path = Path(key)
        self._assert_root_binding_for(path)
        namespace = self._owned_namespace(path)
        if namespace is None:
            raise StorageCollisionError("storage_key_outside_managed_root")
        if self.capabilities.object_identity is not ObjectIdentity.INODE:
            raise StorageCollisionError("legacy_storage_object_changed")
        after, digest = _read_proof(path, expected_size)
        if digest != expected_sha256.lower():
            raise StorageCollisionError("legacy_storage_content_mismatch")
        return CreationReceipt(
            key=str(path),
            size=after.st_size,
            token=local_generation_token(digest, *_identity(after)),
            backend="local",
            namespace=namespace,
            device=after.st_dev,
            inode=after.st_ino,
            ctime_ns=after.st_ctime_ns,
        )

    def verify_destructive_access(self, keys: list[str]) -> None:
        # Probe every distinct parent because nested ACLs/read-only submounts
        # can differ beneath one configured root. mkstemp is O_EXCL: cleanup
        # targets only the inode this probe just created.
        if any(self.direct_path(key) is None for key in keys):
            return super().verify_destructive_access(keys)
        paths = [Path(key) for key in keys]
        for path in paths:
            self._assert_root_binding_for(path)
        for parent in {path.parent for path in paths}:
            fd, probe_name = tempfile.mkstemp(
                prefix=".printstash-delete-probe-", dir=parent
            )
            os.close(fd)
            Path(probe_name).unlink()

    @guarded_storage_destruction
    def move(self, src_key: str, dest_key: str) -> None:
        del src_key, dest_key
        raise RuntimeError("unchecked_storage_move_disabled")

    def stat_size(self, key: str) -> int:
        return Path(key).stat().st_size

    def object_info(self, key: str) -> StorageObjectInfo | None:
        try:
            stat = Path(key).stat()
        except FileNotFoundError:
            return None
        return StorageObjectInfo(
            size=stat.st_size,
            etag=f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"',
        )

    def read_bytes(self, key: str) -> bytes:
        return Path(key).read_bytes()

    def stream_chunks(self, key: str, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
        with Path(key).open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                yield chunk

    def download_to_path(self, key: str, dest: Path) -> Path:
        self._assert_root_binding_for(dest)
        with Path(key).open("rb") as source:
            return _copy_stream_create_only(source, dest)

    def upload_file(self, src: Path, key: str) -> None:
        with src.open("rb") as source:
            self.create_stream(source, key)

    def ensure_setup(self) -> None:
        # Never mkdir a configured vault root. A missing bind mount must leave
        # the application readable/recoverable rather than writing into a new
        # directory in the container or host filesystem.
        self._startup_checked = True
        configured_roots = {
            "data": Path(self.data_dir).expanduser(),
            "thumb": Path(self.thumb_dir).expanduser(),
        }
        missing = [role for role, root in configured_roots.items() if not root.is_dir()]
        self._root_binding_diagnostics = {role: "missing" for role in missing}
        self._roots_ready = not missing and all(
            self._bind_root(role, root) for role, root in configured_roots.items()
        )
        if not self._roots_ready:
            self.recovery_mode = True
            self._capabilities = StorageCapabilities(
                conditional_create=False,
                object_identity=ObjectIdentity.NONE,
                verified_delete=False,
                conditional_replace=False,
                namespace_ownership=True,
                direct_path=True,
            )
            self._probe_diagnostics = {
                "probed": True,
                "roots_ready": False,
                "root_bindings": self._root_binding_diagnostics,
            }
            return
        self.recovery_mode = False
        roots = (
            self._probe_root(LocalRootRole.DATA, self.data_dir),
            self._probe_root(LocalRootRole.THUMB, self.thumb_dir),
        )
        auxiliary = (
            [self._probe_root(LocalRootRole.BACKUP, self.backup_dir)]
            if self.backup_dir.is_dir()
            else []
        )
        auxiliary.extend(
            self._probe_root(LocalRootRole.EXTERNAL, root)
            for root in self._external_roots
            if root.is_dir()
        )
        self._publication_roots = (*roots, *auxiliary)
        for root in self._publication_roots:
            self.report_root_warnings(root)
        hardlinks = all(root.hardlink for root in roots)
        exclusive_create = all(root.exclusive_create for root in roots)
        directory_fsync = all(root.directory_fsync for root in roots)
        stable_inodes = (
            hardlinks
            and directory_fsync
            and all(root.fs_kind == "local" for root in roots)
        )
        self._capabilities = StorageCapabilities(
            conditional_create=hardlinks or exclusive_create,
            object_identity=(
                ObjectIdentity.INODE if stable_inodes else ObjectIdentity.NONE
            ),
            verified_delete=stable_inodes,
            conditional_replace=stable_inodes,
            namespace_ownership=True,
            direct_path=True,
            local_warnings=tuple(
                warning for root in self._publication_roots for warning in root.warnings
            ),
        )
        staged_hardlink = self._probe_staged_hardlink()
        self.probe_staging(Path(settings.staging_dir))
        if (
            not staged_hardlink
            and self.staging_probe is not None
            and self.staging_probe.hardlink
        ):
            logger.warning(
                "imports copy every staged file: staging (%s) cannot hard-link "
                "into the library (%s). Keep both on one mount, the single "
                "VAULT_DATA_ROOT volume, to publish imports without copying.",
                settings.staging_dir,
                self.data_dir,
            )
        self._probe_diagnostics = {
            "probed": True,
            "roots_ready": True,
            "directory_fsync": directory_fsync,
            "staged_hardlink": staged_hardlink,
            "root_bindings": self._root_binding_diagnostics,
            "roots": [root.as_dict() for root in self._publication_roots],
        }

    def _probe_staged_hardlink(self) -> bool:
        """Whether ``move_in`` can publish a staged file without copying it."""
        staging = Path(settings.staging_dir).expanduser()
        try:
            staging.mkdir(parents=True, exist_ok=True)
            fd, source_name = tempfile.mkstemp(
                prefix=".printstash-staged-link-probe-", dir=staging
            )
        except OSError:
            return False
        os.close(fd)
        source = Path(source_name)
        target = Path(self.data_dir) / f"{source.name}.link"
        try:
            publish_staged_file(source, target, strategy=PublicationStrategy.LINK)
            return True
        except OSError:
            return False
        finally:
            target.unlink(missing_ok=True)
            source.unlink(missing_ok=True)

    @guarded_storage_destruction
    def delete(self, key: str) -> None:
        del key
        raise RuntimeError("unchecked_storage_delete_disabled")

    def list_keys(self, prefix: str = "") -> list[str]:
        root = Path(prefix) if prefix else self.data_dir
        if not root.exists():
            return []
        return [
            str(p)
            for p in root.rglob("*")
            if p.is_file() and p.name != self._BINDING_FILENAME
        ]

    def walk_keys(self, prefix: str = "") -> Iterator[str]:
        root = Path(prefix) if prefix else self.data_dir
        if not root.exists():
            return
        for p in root.rglob("*"):
            if p.is_file() and p.name != self._BINDING_FILENAME:
                yield str(p)

    def usage(self, prefix: str = "") -> dict:
        root = Path(prefix) if prefix else self.data_dir
        total_size = 0
        object_count = 0
        if root.exists():
            for path in root.rglob("*"):
                if not path.is_file() or path.name == self._BINDING_FILENAME:
                    continue
                try:
                    total_size += path.stat().st_size
                    object_count += 1
                except OSError:
                    continue
        return {
            "backend": "local",
            "prefix": str(root),
            "object_count": object_count,
            "total_size_bytes": total_size,
        }

    def capacity(self) -> StorageCapacity:
        """Measure the filesystem that actually contains managed Vault bytes."""
        root = Path(settings.data_dir).expanduser().resolve(strict=False)
        candidate = root
        while not candidate.exists() and candidate != candidate.parent:
            candidate = candidate.parent
        stats = os.statvfs(candidate)
        total = stats.f_blocks * stats.f_frsize
        available = stats.f_bavail * stats.f_frsize
        return StorageCapacity(
            total_bytes=total,
            used_bytes=max(0, total - available),
            available_bytes=available,
            quota_bytes=None,
            measured_at=utcnow(),
            method="filesystem_statvfs",
            reliability=CapacityReliability.EXACT,
        )

    def delivery_diagnostics(self) -> dict:
        return {"mode": "local", "native_candidate": False, "ranges": True}

    def write_state(self) -> StorageWriteState:
        """Re-read both root markers, which can change while the process runs.

        Only a root that startup already found without a marker is offered for
        confirmation. One that loses its marker later is most likely an empty
        mount point, and confirming it would adopt the wrong disk. Startup alone
        turns writes on, so roots confirmed since then leave a restart pending.

        The answer covers both roots together: losing either one is reported,
        although writes to the other root still succeed.
        """
        confirmed = True
        for role, configured in (("data", self.data_dir), ("thumb", self.thumb_dir)):
            root = Path(configured).expanduser()
            if not root.is_dir():
                return StorageWriteState.BLOCKED
            if self._bind_root(role, root):
                continue
            if (
                not self.recovery_mode
                or self._root_binding_diagnostics.get(role) != "binding_missing"
            ):
                return StorageWriteState.BLOCKED
            confirmed = False
        if not confirmed:
            return StorageWriteState.ROOTS_UNCONFIRMED
        if self.recovery_mode:
            return StorageWriteState.RESTART_PENDING
        return super().write_state()

    def health_probe(self) -> dict:
        # Re-read both sentinels so a mount disappearing after startup is
        # reflected immediately. This is validation only; `_bind_root` never
        # enrolls or creates a marker.
        data_root = Path(self.data_dir).expanduser()
        thumb_root = Path(self.thumb_dir).expanduser()
        data_ok = data_root.is_dir() and self._bind_root("data", data_root)
        thumb_ok = thumb_root.is_dir() and self._bind_root("thumb", thumb_root)
        self._roots_ready = data_ok and thumb_ok
        return {
            "backend": "local",
            "ok": data_ok and thumb_ok and self._roots_ready,
            "data_dir": str(self.data_dir),
            "thumb_dir": str(self.thumb_dir),
            "capabilities": self.capabilities.as_dict(),
            "diagnostics": self.probe_diagnostics,
        }


# ---------------------------------------------------------------------------
# Legacy local-root enrollment
# ---------------------------------------------------------------------------


def enroll_legacy_local_root(
    root: Path,
    *,
    role: str,
    installation: str,
    proofs: list[tuple[Path, int, str | None]],
    allow_empty: bool = False,
    allow_size_only: bool = False,
) -> bool:
    """Enroll a pre-ledger root only after deterministic content proof.

    Existing v0.12 roots have no marker. A non-empty root is accepted only when
    every selected DB-referenced object still has its recorded size and hash.
    Empty roots are accepted solely for a brand-new, unconfigured installation.
    """
    # Callers may provide a path-like test double or another pathlib-compatible
    # wrapper.  Normalize at this boundary so marker I/O always uses the
    # backend's validated filesystem seam rather than relying on wrapper
    # implementation details.
    root = Path(str(root))
    if not root.is_dir():
        return False
    marker = root / LocalStorageBackend._BINDING_FILENAME
    expected = {
        "format": LocalStorageBackend._BINDING_FORMAT,
        "installation": installation,
        "role": role,
    }
    legacy_marker = False
    try:
        actual = json.loads(marker.read_text(encoding="utf-8"))
        if (
            isinstance(actual, dict)
            and type(actual.get("format")) is int
            and actual == expected
        ):
            return True
        if actual != {"installation": installation, "role": role}:
            return False
        legacy_marker = True
    except FileNotFoundError:
        pass
    except OSError, ValueError, TypeError:
        return False
    if not proofs and not allow_empty:
        return False
    for path, expected_size, expected_sha256 in proofs:
        # A size-only claim cannot distinguish the intended legacy mount from
        # an unrelated file tree.  The sole exception is the thumbnail root
        # physically co-located under an already hash-proven data root; the
        # caller sets that explicit narrow flag.
        if not allow_size_only and (
            not expected_sha256
            or len(expected_sha256) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in expected_sha256)
        ):
            return False
        try:
            candidate = path.expanduser().resolve(strict=True)
            boundary = root.resolve(strict=True)
            if candidate == boundary or not candidate.is_relative_to(boundary):
                return False
            stat = candidate.stat()
            if stat.st_size != expected_size:
                return False
            if expected_sha256 is not None:
                digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
                if digest != expected_sha256.lower():
                    return False
        except OSError:
            return False
    marker_to_write = marker
    temporary_marker: Path | None = None
    if legacy_marker:
        # Upgrade an explicitly proven pre-format marker atomically.  Re-read
        # it first so an administrator or another process cannot have changed
        # the binding while the content proofs were being computed.
        try:
            if json.loads(marker.read_text(encoding="utf-8")) != {
                "installation": installation,
                "role": role,
            }:
                return False
        except OSError, ValueError, TypeError:
            return False
        temporary_marker = marker.with_name(f".{marker.name}.{uuid.uuid4().hex}.tmp")
        marker_to_write = temporary_marker
    try:
        with marker_to_write.open("x", encoding="utf-8") as handle:
            json.dump(expected, handle, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        if temporary_marker is not None:
            os.replace(temporary_marker, marker)
        fsync_directory(root)
    except FileExistsError:
        if temporary_marker is not None:
            temporary_marker.unlink(missing_ok=True)
        try:
            return json.loads(marker.read_text(encoding="utf-8")) == expected
        except OSError, ValueError, TypeError:
            return False
    except OSError:
        if temporary_marker is not None:
            temporary_marker.unlink(missing_ok=True)
        return False
    return True
