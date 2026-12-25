"""Which managed root holds each of many local keys, for one bulk read."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path

from .contracts import StorageCollisionError

_SHARED_DIRECTORY_DEPTH = 64


def _is_link(path: str) -> bool:
    """Unlike ``os.path.islink``, let a key no file system accepts raise."""
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except OSError:
        return False


def bulk_namespaces(roots: Sequence[tuple[str, Path]]) -> Callable[[str], str]:
    """Resolve each root and directory once, and only the last name per key.

    The answers are those of ``LocalStorageBackend.namespace_for``. The last
    name is still looked up every time: a link there can leave the managed root
    while its directory does not. A key nested past ``_SHARED_DIRECTORY_DEPTH``
    is resolved whole instead of by recursion.
    """
    configured_roots = [(role, str(root)) for role, root in roots]

    @lru_cache(maxsize=None)
    def root_namespace(role: str, configured: str) -> tuple[str, str, str]:
        root = os.path.realpath(configured)
        return f"{role}:{root}", root, os.path.join(root, "")

    def resolve(path: str) -> str:
        parent, name = os.path.split(path)
        if (
            name in {"", ".", ".."}
            or path.count(os.sep) > _SHARED_DIRECTORY_DEPTH
            or _is_link(path)
        ):
            return os.path.realpath(path)
        return os.path.join(directory(parent), name)

    directory = lru_cache(maxsize=1024)(resolve)

    def namespace_for(key: str) -> str:
        resolved = resolve(key)
        for role, configured in configured_roots:
            namespace, root, prefix = root_namespace(role, configured)
            if resolved == root or resolved.startswith(prefix):
                return namespace
        raise StorageCollisionError("storage_key_outside_managed_root")

    return namespace_for
