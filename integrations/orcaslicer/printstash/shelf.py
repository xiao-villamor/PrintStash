"""Library files on this computer, so the plate can tell where its parts came from.

Orca remembers the path each part was loaded from and nothing else a plugin can set.
A file is therefore kept in a folder named after its id in PrintStash.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_KEPT_DAYS = 30
_LONGEST_NAME = 200


@dataclass(frozen=True)
class Part:
    """An object on the plate: its name in Orca and the file it was loaded from."""

    name: str
    path: str = ""

    @property
    def names(self) -> tuple[str, ...]:
        """What to look it up by when it did not come from the library.

        A part of a project has the project's path, and its own name says more.
        """
        loaded = re.split(r"[\\/]", self.path)[-1]
        return tuple(dict.fromkeys(name for name in (loaded, self.name) if name))


class Shelf:
    def __init__(self, folder: Path, url: str) -> None:
        """Ids belong to one server, so each server has its own folder."""
        self._root = folder
        self._folder = folder / hashlib.sha256(url.encode()).hexdigest()[:16]

    def tidy(self, now: float | None = None) -> None:
        """Forget files nobody placed for a month."""
        oldest = (time.time() if now is None else now) - _KEPT_DAYS * 86400
        for folder in self._root.glob("*/*/*"):
            if folder.is_dir() and folder.stat().st_mtime < oldest:
                shutil.rmtree(folder, ignore_errors=True)

    def model(self, file_id: int, name: str) -> Path:
        return self._place("models", file_id, name)

    def project(self, file_id: int, name: str) -> Path:
        return self._place("projects", file_id, name)

    def _place(self, kind: str, file_id: int, name: str) -> Path:
        leaf = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(". ") or "model"
        stem, dot, ending = leaf.rpartition(".")
        if len(leaf) > _LONGEST_NAME:
            leaf = f"{stem[: _LONGEST_NAME - len(ending)]}{dot}{ending}"
        return self._folder / kind / str(file_id) / leaf

    def file_id(self, part: Part) -> int | None:
        """The library file a part was loaded from, when it came from this server.

        For a part of a kept project, the Revision that has the project.
        """
        try:
            _kind, number, _name = (
                Path(part.path).relative_to(self._folder).parts if part.path else ()
            )
        except ValueError:
            return None
        return int(number) if number.isdecimal() else None

    def sources(self, parts: Iterable[Part]) -> tuple[dict[str, object], ...]:
        known = {
            (part.name, file_id)
            for part in parts
            if (file_id := self.file_id(part)) is not None
        }
        return tuple({"name": name, "file_id": id_} for name, id_ in sorted(known))
