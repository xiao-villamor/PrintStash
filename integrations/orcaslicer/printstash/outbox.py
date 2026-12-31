"""Exports on their way to PrintStash, kept on disk until the server has them.

Orca gives a plugin its own folder. An export is copied there while Orca writes
the file, so uploading never delays an export and survives closing Orca.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path

_LONGEST_LIST = 50
_MOST_SLICED = 4


class State(StrEnum):
    SLICED = "sliced"
    """Sliced for a printer whose slicer step never says it was exported."""
    WAITING = "waiting"
    SENDING = "sending"
    FILING = "filing"
    SAVED = "saved"
    FAILED = "failed"


class Project(StrEnum):
    """The 3MF project of an export, on its own way to PrintStash."""

    NONE = "none"
    EXPECTED = "expected"
    """Orca has not written it yet; only its window thread can."""
    READY = "ready"
    SAVED = "saved"
    FAILED = "failed"


@dataclass(frozen=True)
class Export:
    id: str
    name: str
    size: int
    created: float
    state: State
    source: str = ""
    problem: str = ""
    detail: str = ""
    job_id: str = ""
    model_id: int | None = None
    attempts: int = 0
    next_try: float = 0.0
    file_id: int | None = None
    label: str = ""
    notes: str = ""
    sources: tuple[dict[str, object], ...] = ()
    project: Project = Project.NONE

    @property
    def owes_project(self) -> bool:
        return self.state is State.SAVED and self.project is Project.READY

    @property
    def settled(self) -> bool:
        return self.state is State.SAVED and not self.owes_project


class Outbox:
    """Every method may be called from any of Orca's threads."""

    def __init__(self, folder: Path, now: Callable[[], float] = time.time) -> None:
        self._folder = folder
        self._now = now
        self._lock = threading.RLock()
        folder.mkdir(parents=True, exist_ok=True)
        self._exports = {export.id: export for export in self._read()}
        self._drop_strays()

    def _read(self) -> list[Export]:
        found = []
        for record in self._folder.glob("*.json"):
            try:
                stored = json.loads(record.read_text(encoding="utf-8"))
                export = Export(
                    **{
                        **stored,
                        "state": State(stored["state"]),
                        "project": Project(stored.get("project", Project.NONE)),
                        "sources": tuple(stored.get("sources", ())),
                    }
                )
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if export.state is State.SENDING:
                export = replace(export, state=State.WAITING)
            if export.project is Project.EXPECTED or (
                export.project is Project.READY
                and not self.project_file(export).is_file()
            ):
                export = replace(export, project=Project.NONE)
            found.append(export)
        return found

    def _drop_strays(self) -> None:
        for file in self._folder.iterdir():
            export = self._exports.get(file.name.split(".")[0])
            if (
                export is None
                or (export.state is State.SAVED and file.suffix == ".gcode")
                or (export.project is not Project.READY and file.suffix == ".3mf")
            ):
                file.unlink(missing_ok=True)

    def project_file(self, export: Export) -> Path:
        return self._folder / f"{export.id}.3mf"

    def file(self, export: Export) -> Path:
        return self._folder / f"{export.id}.gcode"

    def _store(self, export: Export) -> Export:
        record = self._folder / f"{export.id}.json"
        draft = record.with_suffix(".part")
        draft.write_text(json.dumps(asdict(export)), encoding="utf-8")
        os.replace(draft, record)
        self._exports[export.id] = export
        return export

    def add(
        self,
        source: Path,
        name: str,
        state: State = State.WAITING,
        **known: object,
    ) -> Export:
        export = Export(
            id=uuid.uuid4().hex,
            name=name,
            size=source.stat().st_size,
            created=self._now(),
            state=state,
            source=str(source) if state is State.SLICED else "",
            **known,
        )
        shutil.copyfile(source, self.file(export))
        with self._lock:
            if state is State.SLICED:
                self._forget_older_slices(export.source)
            self._store(export)
            self._trim()
        return export

    def _forget_older_slices(self, source: str) -> None:
        sliced = [e for e in self.all() if e.state is State.SLICED]
        for index, export in enumerate(sliced, start=1):
            if export.source == source or index >= _MOST_SLICED:
                self.remove(export.id)

    def _trim(self) -> None:
        saved = [export for export in self.all() if export.settled]
        excess = len(self._exports) - _LONGEST_LIST
        for export in reversed(saved[-excess:] if excess > 0 else []):
            self.remove(export.id)

    def all(self) -> list[Export]:
        """Newest first."""
        with self._lock:
            return sorted(self._exports.values(), key=lambda e: e.created, reverse=True)

    def get(self, export_id: str) -> Export | None:
        with self._lock:
            return self._exports.get(export_id)

    def update(self, export_id: str, **changes: object) -> Export | None:
        """None when the export was removed while it was being worked on."""
        with self._lock:
            export = self._exports.get(export_id)
            if export is None:
                return None
            export = self._store(replace(export, **changes))
            if export.state is State.SAVED:
                self.file(export).unlink(missing_ok=True)
            if export.project in {Project.SAVED, Project.FAILED}:
                self.project_file(export).unlink(missing_ok=True)
            return export

    def remove(self, export_id: str) -> None:
        with self._lock:
            export = self._exports.pop(export_id, None)
            if export is not None:
                (self._folder / f"{export.id}.json").unlink(missing_ok=True)
                self.file(export).unlink(missing_ok=True)
                self.project_file(export).unlink(missing_ok=True)

    def queue(self, export_id: str) -> None:
        """Send it as soon as possible, whatever happened before."""
        export = self.get(export_id)
        if export is None or export.state not in {
            State.SLICED,
            State.FAILED,
            State.WAITING,
        }:
            return
        self.update(
            export_id,
            state=State.FILING if export.job_id else State.WAITING,
            problem="",
            detail="",
            attempts=0,
            next_try=0.0,
        )

    def pending(self) -> list[Export]:
        """Oldest first, so a printer's Revisions keep the order of the exports."""
        return [
            export
            for export in reversed(self.all())
            if export.state in {State.WAITING, State.FILING} or export.owes_project
        ]
