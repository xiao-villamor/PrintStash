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

from .outbox import Export, Outbox, State
from .server import Address, Problem, Server, ServerError, parse_address

_BACKOFF = (15, 60, 300, 900)
_JOB_POLL = 1.0
_CONTAINER = b"PK\x03\x04"


@dataclass(frozen=True)
class Settings:
    """What Orca keeps in its own plugin settings. The password is never here."""

    url: str = ""
    username: str = ""
    api_key: str = ""
    collection: str = ""
    collection_label: str = ""
    saving: bool = True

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
        return cls(**texts, saving=values.get("saving") is not False)


class Host(Protocol):
    """What the service needs from OrcaSlicer."""

    def save_settings(self, settings: dict[str, object]) -> bool: ...

    def changed(self) -> None: ...

    def saved(self, export: Export) -> None: ...

    def failed(self, export: Export) -> None: ...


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
        self.outbox = Outbox(folder, now)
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

    def save_exports(self, on: bool) -> None:
        self._keep(replace(self.settings, saving=on))
        self._host.changed()

    def server(self) -> Server:
        return self._connect(parse_address(self.settings.url), self.settings.api_key)

    def export(self, source: Path, output_name: str) -> Export:
        return self._added(self.outbox.add(source, upload_name(output_name, source)))

    def sliced(self, source: Path, name: str) -> Export:
        return self._added(
            self.outbox.add(source, upload_name(name, source), State.SLICED)
        )

    def _added(self, export: Export) -> Export:
        self._host.changed()
        self._wake.set()
        return export

    def print_sent(self, name: str) -> None:
        """Orca sent a print and does not say which plate: only one leaves no doubt."""
        sliced = [e for e in self.outbox.all() if e.state is State.SLICED]
        if len(sliced) == 1:
            if name:
                self.outbox.update(sliced[0].id, name=f"{name}.gcode")
            self.retry(sliced[0].id)

    def retry(self, export_id: str) -> None:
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
            if export.state is State.WAITING:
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
                self.outbox.file(export),
                export.name,
                self.settings.collection,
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
            export.id, state=State.SAVED, model_id=job.model_id, problem=""
        )
        self._host.changed()
        if saved is not None:
            self._host.saved(saved)

    def _put_off(self, export: Export, error: ServerError) -> None:
        if self._stopping:
            return
        state = State.FILING if export.state is State.FILING else State.WAITING
        job_id = export.job_id
        if error.problem is Problem.IMPORT_FAILED:
            job_id = ""
        delay = _BACKOFF[min(export.attempts, len(_BACKOFF) - 1)]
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
