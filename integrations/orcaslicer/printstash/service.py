"""Everything the plugin does that is not a call into OrcaSlicer.

One background thread sends the exports. The rest of Orca talks to it through
``Service``, whose methods return at once and may be called from any thread.
"""

from __future__ import annotations

import os
import re
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Protocol

from .outbox import Export, Outbox, Project, State
from .server import (
    Address,
    FoundModel,
    Problem,
    Server,
    ServerError,
    SourceFile,
    Upload,
    parse_address,
)
from .shelf import Part, Shelf

_BACKOFF = (15, 60, 300, 900)
_JOB_POLL = 1.0
_CONTAINER = b"PK\x03\x04"
_FEWEST_FOUND = 12
MOST_FOUND = 200
_LONGEST_LABEL = 128
_LONGEST_NOTE = 4096
_LONGEST_ASKED = 512
_MOST_ASKED = 100
"""Parts of one plate to ask about; the panel could not show more."""


@dataclass(frozen=True)
class Settings:
    """What Orca keeps in its own plugin settings. The password is never here."""

    url: str = ""
    username: str = ""
    api_key: str = ""
    collection: str = ""
    collection_label: str = ""
    saving: bool = True
    projects: bool = True
    panel: bool = True
    tip: bool = True
    """Until the user dismisses it: how to stop Orca's question for each file."""

    @property
    def connected(self) -> bool:
        return bool(self.url and self.api_key)

    @classmethod
    def read(cls, stored: object) -> Settings:
        values = stored if isinstance(stored, dict) else {}
        texts = {
            name: value.strip()
            for name in ("url", "username", "api_key", "collection", "collection_label")
            if isinstance(value := values.get(name), str)
        }
        switches = {
            name: values.get(name) is not False
            for name in ("saving", "projects", "panel", "tip")
        }
        return cls(**texts, **switches)


@dataclass(frozen=True)
class Note:
    """What the user wants to remember about the next G-code."""

    label: str = ""
    notes: str = ""


class Host(Protocol):
    """What the service needs from OrcaSlicer."""

    def save_settings(self, settings: dict[str, object]) -> bool: ...

    def changed(self) -> None: ...

    def saved(self, export: Export) -> None: ...

    def failed(self, export: Export) -> None: ...

    def note_used(self) -> None: ...


def upload_name(output_name: str, content: Path) -> str:
    """The name to file it under: Orca also names plain G-code after its 3MF."""
    name = re.split(r"[\\/]", output_name)[-1]
    with content.open("rb") as file:
        container = file.read(len(_CONTAINER)) == _CONTAINER
    if name.lower().endswith(".gcode.3mf") and not container:
        name = name[: -len(".3mf")]
    elif not name.lower().endswith((".gcode", ".gco", ".bgcode", ".gcode.3mf")):
        name += ".gcode"
    return name


def computer_name() -> str:
    """Without the socket module, whose lookups Orca asks permission for."""
    if hasattr(os, "uname"):
        return os.uname().nodename.split(".")[0]
    return os.environ.get("COMPUTERNAME", "")


class Service:
    def __init__(
        self,
        folder: Path,
        settings: Settings,
        host: Host,
        connect: Callable[[Address, str], Server] = Server,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.outbox = Outbox(folder / "outbox", now)
        self._library = folder / "library"
        self.parts: tuple[Part, ...] = ()
        self.note = Note()
        self._noting = threading.Lock()
        self.settings = settings
        self._host = host
        self._connect = connect
        self._now = now
        self._wake = threading.Event()
        self._stopping = False
        self._sending: Server | None = None
        self._progress: dict[str, float] = {}
        self.connecting = False
        self.connect_problem: ServerError | None = None

    def connect(self, url: str, username: str, password: str, key: str) -> None:
        """Runs in its own thread: a slow server must not freeze Orca."""
        self.connecting, self.connect_problem = True, None
        self._host.changed()
        try:
            server = self._connect(parse_address(url), key).find()
            if not key:
                key_name = f"OrcaSlicer {computer_name()}".strip()
                key = server.sign_in(username, password, key_name)
                server = self._connect(server.address, key)
            server.check_key()
            self._keep(
                replace(
                    self.settings
                    if self.settings.url == str(server.address)
                    else Settings(),
                    url=str(server.address),
                    username=username,
                    api_key=key,
                )
            )
        except ServerError as error:
            self.connect_problem = error
        finally:
            self.connecting = False
            self._host.changed()
        if self.connect_problem is None:
            self.retry_all()

    def _keep(self, settings: Settings) -> None:
        if not self._host.save_settings(asdict(settings)):
            raise ServerError(Problem.NOT_STORED)
        self.settings = settings

    def disconnect(self) -> None:
        self._keep(replace(self.settings, api_key=""))
        self._host.changed()

    def choose_collection(self, path: str, label: str) -> None:
        self._keep(replace(self.settings, collection=path, collection_label=label))
        self._host.changed()

    def switch(self, name: str, on: bool) -> None:
        """Turn one of the settings that are on or off."""
        self._keep(replace(self.settings, **{name: on}))
        self._host.changed()

    def server(self) -> Server:
        return self._connect(parse_address(self.settings.url), self.settings.api_key)

    def shelf(self) -> Shelf:
        return Shelf(self._library, self.settings.url)

    def set_note(self, label: str, notes: str) -> None:
        with self._noting:
            self.note = Note(
                label.strip()[:_LONGEST_LABEL], notes.strip()[:_LONGEST_NOTE]
            )

    def _take_note(self) -> dict[str, str]:
        """A note belongs to one G-code, the next one that is saved."""
        with self._noting:
            note, self.note = self.note, Note()
        if note != Note():
            self._host.note_used()
        return asdict(note)

    def export(self, source: Path, output_name: str) -> Export:
        export = self.outbox.add(
            source,
            upload_name(output_name, source),
            sources=self.shelf().sources(self.parts),
            project=Project.EXPECTED if self.settings.projects else Project.NONE,
            **self._take_note(),
        )
        return self._added(export)

    def sliced(self, source: Path, name: str) -> Export:
        export = self.outbox.add(
            source,
            upload_name(name, source),
            State.SLICED,
            sources=self.shelf().sources(self.parts),
        )
        return self._added(export)

    def copy_projects(self, write: Callable[[Path], object] | None) -> None:
        """Let Orca write the projects it owes; without *write*, it owes none."""
        for export in self.outbox.all():
            if export.project is not Project.EXPECTED:
                continue
            if write is None:
                self.outbox.update(export.id, project=Project.NONE)
            else:
                self.copy_project(export, write)

    def copy_project(self, export: Export, write: Callable[[Path], object]) -> None:
        try:
            write(self.outbox.project_file(export))
            project = Project.READY
        except Exception:  # noqa: BLE001 - the export is worth more than its project
            traceback.print_exc()
            project = Project.FAILED
        self.outbox.update(export.id, project=project)
        self._wake.set()

    def find_models(self, query: str, count: int) -> tuple[list[FoundModel], int]:
        return self.server().models(query, min(max(count, _FEWEST_FOUND), MOST_FOUND))

    def fetch(self, file: SourceFile) -> Path:
        """Bring a library file to this computer, once."""
        target = self.shelf().model(file.id, file.name)
        if not target.is_file() or target.stat().st_size != file.size:
            self.server().download(f"/api/v1/files/{file.id}/download", target)
        target.parent.touch()
        return target

    def fetch_project(self, file_id: int, name: str) -> Path:
        target = self.shelf().project(file_id, name)
        if not target.is_file():
            self.server().download(f"/api/v1/files/{file_id}/project", target)
        target.parent.touch()
        return target

    def plate(self) -> dict[str, object]:
        """What PrintStash knows about the parts on the plate, for the panel."""
        shelf = self.shelf()
        parts = self.parts[:_MOST_ASKED]
        questions = {
            part: [file_id]
            if (file_id := shelf.file_id(part)) is not None
            else [name for name in part.names if len(name) <= _LONGEST_ASKED]
            for part in parts
        }
        asked = dict.fromkeys(ask for asks in questions.values() for ask in asks)
        found = self.server().history(
            [ask for ask in asked if isinstance(ask, int)],
            [ask for ask in asked if isinstance(ask, str)],
        )
        answers = {
            answer.get("file_id") or answer.get("name"): answer for answer in found
        }
        models: dict[object, dict[str, object]] = {}
        unmatched: dict[str, list[str]] = {"ambiguous": [], "not_found": []}
        for part, asks in questions.items():
            told = [answers[ask] for ask in asks if ask in answers]
            known = next((a["model"] for a in told if a["match"] == "matched"), None)
            if known is not None:
                models.setdefault(known["id"], known)
                continue
            several = any(a["match"] == "ambiguous" for a in told)
            unmatched["ambiguous" if several else "not_found"].append(part.name)
        return {
            "models": list(models.values()),
            **{kind: list(dict.fromkeys(names)) for kind, names in unmatched.items()},
        }

    def _added(self, export: Export) -> Export:
        self._host.changed()
        self._wake.set()
        return export

    def print_sent(self, name: str) -> Export | None:
        """Orca sent a print and does not say which plate: only one leaves no doubt."""
        sliced = [e for e in self.outbox.all() if e.state is State.SLICED]
        if len(sliced) != 1:
            return None
        if name:
            self.outbox.update(sliced[0].id, name=f"{name}.gcode")
        self.retry(sliced[0].id)
        return sliced[0]

    def retry(self, export_id: str) -> None:
        export = self.outbox.get(export_id)
        if export is not None and export.state is State.SLICED:
            self.outbox.update(export_id, **self._take_note())
        self.outbox.queue(export_id)
        self._host.changed()
        self._wake.set()

    def retry_all(self) -> None:
        for export in self.outbox.all():
            if export.state is State.WAITING or export.problem in {
                Problem.KEY_REFUSED,
                Problem.PERMISSION,
            }:
                self.outbox.queue(export.id)
        self._host.changed()
        self._wake.set()

    def remove(self, export_id: str) -> None:
        self.outbox.remove(export_id)
        self._host.changed()

    def progress(self, export: Export) -> float:
        return self._progress.get(export.id, 0.0)

    def start(self) -> None:
        self.shelf().tidy()
        threading.Thread(target=self._run, name="printstash", daemon=True).start()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        sending = self._sending
        if sending is not None:
            sending.close()

    def _run(self) -> None:
        while not self._stopping:
            self._wake.clear()
            try:
                wait = self.step()
            except OSError:
                traceback.print_exc()
                wait = _BACKOFF[1]
            if wait != 0 and not self._stopping:
                self._wake.wait(wait)

    def step(self) -> float | None:
        """Work on one export. Returns the seconds to wait, None without work."""
        if not self.settings.connected:
            return None
        pending = self.outbox.pending()
        if not pending:
            return None
        export = min(pending, key=lambda e: e.next_try)
        delay = export.next_try - self._now()
        if delay > 0:
            return delay
        try:
            self._sending = self.server()
            if export.owes_project:
                self._keep_project(self._sending, export)
            elif export.state is State.WAITING:
                self._upload(self._sending, export)
            else:
                self._follow(self._sending, export)
        except ServerError as error:
            self._put_off(export, error)
        finally:
            self._sending = None
        return 0

    def _upload(self, server: Server, export: Export) -> None:
        self.outbox.update(export.id, state=State.SENDING, problem="", detail="")
        self._host.changed()
        try:
            job_id = server.upload(
                Upload(
                    file=self.outbox.file(export),
                    name=export.name,
                    collection=self.settings.collection,
                    sources=export.sources,
                    label=export.label,
                    notes=export.notes,
                ),
                lambda done: self._advance(export, done),
            )
        finally:
            self._progress.pop(export.id, None)
        self.outbox.update(export.id, state=State.FILING, job_id=job_id, attempts=0)
        self._host.changed()

    def _advance(self, export: Export, done: float) -> None:
        if self._stopping:
            raise ServerError(Problem.UNREACHABLE)
        shown = int(self._progress.get(export.id, 0.0) * 20)
        self._progress[export.id] = done
        if int(done * 20) != shown:
            self._host.changed()

    def _follow(self, server: Server, export: Export) -> None:
        job = server.job(export.job_id)
        if not job.finished:
            self.outbox.update(export.id, next_try=self._now() + _JOB_POLL)
            return
        saved = self.outbox.update(
            export.id,
            state=State.SAVED,
            model_id=job.model_id,
            file_id=job.file_id,
            problem="",
            attempts=0,
        )
        self._host.changed()
        if saved is not None:
            self._host.saved(saved)

    def _keep_project(self, server: Server, export: Export) -> None:
        """The G-code is safe by now, so a refused project is only noted down."""
        try:
            if export.file_id is None:
                raise ServerError(Problem.TOO_OLD)
            server.keep_project(export.file_id, self.outbox.project_file(export))
            project = Project.SAVED
        except ServerError as error:
            if error.temporary:
                raise
            project = Project.FAILED
        self.outbox.update(export.id, project=project, attempts=0)
        self._host.changed()

    def _put_off(self, export: Export, error: ServerError) -> None:
        if self._stopping:
            return
        delay = _BACKOFF[min(export.attempts, len(_BACKOFF) - 1)]
        if export.owes_project:
            self.outbox.update(
                export.id,
                attempts=export.attempts + 1,
                next_try=self._now() + delay,
            )
            return
        state = State.FILING if export.state is State.FILING else State.WAITING
        job_id = export.job_id
        if error.problem is Problem.IMPORT_FAILED:
            job_id = ""
        stored = self.outbox.update(
            export.id,
            state=state if error.temporary else State.FAILED,
            problem=error.problem.value,
            detail=error.detail,
            job_id=job_id,
            attempts=export.attempts + 1,
            next_try=self._now() + delay,
        )
        self._host.changed()
        if stored is not None and export.attempts == 0:
            self._host.failed(stored)
