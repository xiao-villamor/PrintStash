"""Joins the tab, the panel beside the plate, the slicing step and the service.

What a method may do depends on the thread Orca calls it from, so each one that needs
the window thread says so.
"""

from __future__ import annotations

import base64
import json
import sys
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

import orca

from . import launch
from .orca_text import join_values, split_values
from .outbox import Export, State
from .page import notice, render
from .server import Problem, ServerError, parse_address
from .service import MOST_FOUND, Service, Settings
from .shelf import Part

if TYPE_CHECKING:
    from . import PrintStashPage

type Tell = Callable[[dict[str, object]], None]
"""Sends a message to the tab, or to the panel: whichever asked."""

NAME = "PrintStash"
STEP_NAME = "Save to PrintStash"
"""Orca remembers which capabilities are on by name alone, so this one differs."""
_HOOK = "slicing_pipeline_plugin"


class Desk:
    settle = 0.25
    """Seconds without another change on the plate before asking about its parts."""

    errand_lasts = 10.0
    """Seconds before the plate may no longer be the one a print was sent from."""
    reading = 4.0
    """Seconds PrintStash usually needs to read the settings of a new G-code."""

    def __init__(self) -> None:
        self.page: PrintStashPage | None = None
        self.panel: object | None = None
        self.service: Service | None = None
        self.language = "en"
        self._plate: dict[str, object] = {"state": "empty"}
        self._asked = 0
        self._searched: dict[Tell, int] = {}
        self._pictures: dict[str, str] = {}
        self._errands: dict[str, tuple[float, Callable[[], object]]] = {}

    def open(self, page: PrintStashPage) -> None:
        self.page = page
        folder = Path(orca.host.plugin.storage())
        self.service = Service(folder, Settings.read(page.stored()), self)
        self.service.start()

    def close(self) -> None:
        if self.service is not None:
            self.service.stop()
        self.close_panel()
        self.page = self.service = None
        self._errands.clear()

    def save_settings(self, settings: dict[str, object]) -> bool:
        return self.page is not None and self.page.save_config(json.dumps(settings))

    def changed(self) -> None:
        if self.service is not None:
            self.tell_page(self._snapshot(self.service))

    def tell_page(self, message: dict[str, object]) -> None:
        if self.page is not None:
            self.page.post_message(message)

    def tell_panel(self, message: dict[str, object]) -> None:
        if self.panel is not None:
            self.panel.post(message)

    def saved(self, export: Export) -> None:
        level = orca.host.ui.NotificationLevel.RegularNotificationLevel
        self._notify(level, "notice.saved", export, lambda: self.view(export.model_id))
        self.look_up()

        def look_again() -> None:
            time.sleep(self.reading)
            self.look_up()

        launch.in_background(look_again)

    def failed(self, export: Export) -> None:
        waiting = export.state is not State.FAILED
        level = orca.host.ui.NotificationLevel.WarningNotificationLevel
        self._notify(level, "notice.waiting" if waiting else "notice.failed", export)

    def note_used(self) -> None:
        self.tell_panel({"type": "note", "label": "", "notes": ""})

    def _show_note(self, service: Service) -> None:
        settings = service.settings
        note = {
            **asdict(service.note),
            "saving": settings.saving,
            "tip": settings.tip,
        }
        self.tell_panel({"type": "note", **note})

    def _notify(
        self,
        level: object,
        message: str,
        export: Export,
        action: Callable[[], object] | None = None,
    ) -> None:
        text = notice(self.language, message, export.name)
        link = notice(self.language, "notice.open") if action else ""
        try:
            orca.host.ui.push_notification(level, text, link, action)
        except RuntimeError:
            pass

    def _snapshot(self, service: Service) -> dict[str, object]:
        settings = service.settings
        problem = service.connect_problem
        return {
            "type": "state",
            "connected": settings.connected,
            "connecting": service.connecting,
            "problem": None
            if problem is None
            else {"code": problem.problem, "detail": problem.detail},
            "url": settings.url,
            "username": settings.username,
            "collection": settings.collection_label or settings.collection,
            "saving": settings.saving,
            "projects": settings.projects,
            "panel": settings.panel,
            "tip": settings.tip,
            "exports": [
                {
                    "id": export.id,
                    "name": export.name,
                    "label": export.label,
                    "size": export.size,
                    "created": export.created,
                    "state": export.state,
                    "project": export.project,
                    "problem": export.problem,
                    "detail": export.detail,
                    "progress": service.progress(export),
                    "viewable": export.model_id is not None,
                }
                for export in service.outbox.all()
            ],
        }

    def read_language(self) -> str:
        self.language = str(orca.host.app_info().get("language") or "en")
        return self.language

    def allow(self, url: str) -> bool:
        """Ask for the server's host now, while Orca can show the question."""
        try:
            address = parse_address(url)
            sys.audit("http.client.connect", None, address.host, address.port)
        except ServerError:
            return True
        except PermissionError:
            return False
        return True

    def keep_permission(self) -> None:
        """Orca forgets what the user allowed each time a plugin is installed."""
        if self.service is not None and self.service.settings.connected:
            self.allow(self.service.settings.url)

    def keep_step(self) -> None:
        """Orca runs a slicing step only when the preset in use names it."""
        service = self.service
        if (
            service is not None
            and service.settings.connected
            and service.settings.saving
        ):
            self._set_step(True)

    def switch(self, name: str, on: bool) -> None:
        if self.service is None:
            return
        self.service.switch(name, on)
        if name == "saving":
            self._set_step(on)
            self._show_note(self.service)
        elif name == "panel" and on:
            self.look_up()
        elif name == "panel":
            self.close_panel()

    def _set_step(self, on: bool) -> None:
        preset = orca.host.preset_bundle().current_process_preset()
        steps = split_values(preset.config_value(_HOOK) or "")
        if (STEP_NAME in steps) is on:
            return
        others = [step for step in steps if step != STEP_NAME]
        value = join_values([*others, STEP_NAME] if on else others)

        def change() -> None:
            try:
                transaction = orca.host.preset.process.begin_update()
                transaction.set(_HOOK, value)
                transaction.commit()
            except RuntimeError:
                traceback.print_exc()

        launch.in_background(change)

    def view(self, model_id: int | None) -> bool:
        """Show PrintStash without leaving the tab.

        On Linux every Orca window forgets its cookies when it closes, so
        PrintStash would ask to sign in each time. The user's browser does not.
        """
        if self.service is None:
            return False
        url = self.service.settings.url + (f"/models/{model_id}" if model_id else "/")
        if sys.platform == "linux" and launch.open_in_browser(url):
            return True
        target = json.dumps(url).replace("<", "\\u003c")
        orca.host.ui.create_window(
            f"<script>location.replace({target})</script>", NAME, 1280, 860
        )
        return True

    def on_window(self, work: Callable[[], object]) -> None:
        """Run *work* on Orca's window thread.

        Orca calls a plugin there when one of its pages sends a message, so a page is
        asked to send one. Without a page that answers in time it does not run.
        """
        token = uuid.uuid4().hex
        self._errands[token] = (time.monotonic() + self.errand_lasts, work)
        errand = {"type": "errand", "token": token}
        self.tell_page(errand)
        self.tell_panel(errand)

    def run_errand(self, token: str) -> None:
        until, work = self._errands.pop(token, (0.0, None))
        if work is not None and time.monotonic() < until:
            work()

    def copy_projects(self, exported: bool) -> None:
        """Needs the window thread. The plate is still the one that was exported."""
        if self.service is not None:
            self.service.copy_projects(_write_project if exported else None)

    def print_sent(self, name: str) -> None:
        """Orca reports a print from a thread that cannot copy the project."""
        service = self.service
        if service is None:
            return
        sent = service.print_sent(name)
        if sent is not None and service.settings.projects:
            self.on_window(lambda: service.copy_project(sent, _write_project))
        self.changed()

    def plate_changed(self) -> None:
        """Needs the window thread."""
        service = self.service
        if service is None:
            return
        parts = _parts_on_plate()
        if parts == service.parts and self.panel is not None:
            return
        service.parts = parts
        self.look_up()

    def look_up(self) -> None:
        """Ask what is known about the plate; only the last question is answered."""
        service = self.service
        if service is None or not (
            service.settings.connected and service.settings.panel
        ):
            return
        if self.panel is None:
            self.panel = orca.host.ui.create_dock_panel(
                html=render("panel.html", self.read_language()),
                title=NAME,
                width=320,
                height=520,
                on_message=self.on_panel_message,
                on_close=self._panel_closed,
                dock="right",
            )
        self._asked += 1
        asked = self._asked
        if not service.parts:
            self._show_plate({"state": "empty"})
            return
        if self._plate["state"] != "ready":
            self._show_plate({"state": "loading"})

        def answer() -> None:
            time.sleep(self.settle)
            if asked != self._asked:
                return
            try:
                plate = {"state": "ready", **service.plate()}
            except ServerError as error:
                plate = {"state": "problem", "problem": error.problem}
            if asked == self._asked:
                self._show_plate(plate)

        launch.in_background(answer)

    def _show_plate(self, plate: dict[str, object]) -> None:
        self._plate = plate
        self.tell_panel({"type": "plate", **plate})

    def close_panel(self) -> None:
        panel, self.panel = self.panel, None
        self._plate = {"state": "empty"}
        if panel is not None:
            panel.close()

    def _panel_closed(self) -> None:
        """The user closed it, so it stays closed until they turn it on again."""
        if self.panel is None:
            return
        self.panel = None
        self._plate = {"state": "empty"}
        if self.service is not None:
            self.service.switch("panel", False)

    def on_panel_message(self, request: object) -> None:
        service = self.service
        if service is None or not isinstance(request, dict):
            return
        number = _number(request, "id")
        match request.get("type"):
            case "refresh":
                self._show_note(service)
                self.tell_panel({"type": "plate", **self._plate})
            case "retry":
                self.allow(service.settings.url)
                self.look_up()
            case "tip":
                service.switch("tip", False)
            case "note":
                service.set_note(_text(request, "label"), _text(request, "notes"))
            case "models":
                self.allow(service.settings.url)
                count = _number(request, "count")
                self.find_models(_text(request, "query"), count, self.tell_panel)
            case "add":
                self.allow(service.settings.url)
                self.add_to_plate(number, _number(request, "file"), self.tell_panel)
            case "view":
                self.view(number)
            case "project":
                name = _text(request, "name") or "project"
                self._open(
                    self.tell_panel,
                    {"type": "opening", "id": number},
                    lambda: service.fetch_project(number, f"{name}.3mf"),
                )
            case "errand":
                self.run_errand(_text(request, "token"))

    def find_models(self, query: str, count: int, tell: Tell) -> None:
        """Post the Models first and their pictures as they arrive."""
        service = self.service
        if service is None:
            return
        searched = self._searched[tell] = self._searched.get(tell, 0) + 1

        def search() -> None:
            answer: dict[str, object] = {"type": "models", "query": query}
            try:
                found, total = service.find_models(query, count)
            except ServerError as error:
                tell({**answer, "problem": error.problem})
                return
            items = [
                {
                    "id": model.id,
                    "name": model.name,
                    "collection": model.collection,
                    "gcodes": model.gcodes,
                    "picture": self._pictures.get(model.thumbnail, ""),
                }
                for model in found
            ]
            tell({**answer, "items": items, "total": total, "most": MOST_FOUND})
            for model in found:
                if searched != self._searched[tell]:
                    return
                if model.thumbnail and model.thumbnail not in self._pictures:
                    self._show_picture(service, model.id, model.thumbnail, tell)

        launch.in_background(search)

    def _show_picture(
        self, service: Service, model_id: int, url: str, tell: Tell
    ) -> None:
        """The page gets the picture itself, never the key that opens it."""
        try:
            content = service.server().thumbnail(url)
        except ServerError:
            return
        if not content:
            return
        picture = f"data:image/webp;base64,{base64.b64encode(content).decode()}"
        self._pictures[url] = picture
        tell({"type": "picture", "id": model_id, "data": picture})

    def add_to_plate(self, model_id: int, file_id: int, tell: Tell) -> None:
        """Without a file, the only one of the Model, or let the user choose."""
        service = self.service
        if service is None:
            return
        about: dict[str, object] = {"type": "adding", "id": model_id}

        def choose() -> None:
            try:
                files = service.server().sources(model_id)
            except ServerError as error:
                tell({**about, "state": "failed", "problem": error.problem})
                return
            wanted = [f for f in files if file_id in {0, f.id}]
            if len(wanted) == 1:
                self._open(tell, about, lambda: service.fetch(wanted[0]))
                return
            listed = [{"id": f.id, "name": f.name, "size": f.size} for f in wanted]
            state = "choose" if wanted else "nothing"
            tell({**about, "state": state, "files": listed})

        launch.in_background(choose)

    def _open(
        self,
        tell: Tell,
        about: dict[str, object],
        fetch: Callable[[], Path],
    ) -> None:
        """Bring a file and open it in this window of Orca."""

        def show(file: Path) -> None:
            try:
                launch.open_in_orca(
                    file, lambda: tell({**about, "state": "second_window"})
                )
            except PermissionError:
                tell({**about, "state": "failed", "problem": Problem.NOT_ALLOWED})
            except OSError:
                traceback.print_exc()
                tell({**about, "state": "failed", "problem": Problem.NOT_OPENED})
            else:
                tell({**about, "state": "opened"})

        def bring() -> None:
            try:
                file = fetch()
            except ServerError as error:
                tell({**about, "state": "failed", "problem": error.problem})
            except OSError:
                traceback.print_exc()
                tell({**about, "state": "failed", "problem": Problem.NOT_OPENED})
            else:
                self.on_window(lambda: show(file))

        launch.in_background(bring)


def _text(request: dict[str, object], name: str) -> str:
    value = request.get(name)
    return value.strip() if isinstance(value, str) else ""


def _number(request: dict[str, object], name: str) -> int:
    value = request.get(name)
    return value if isinstance(value, int) else 0


def _write_project(target: Path) -> None:
    orca.host.plater().export_3mf_copy(str(target))


def _parts_on_plate() -> tuple[Part, ...]:
    try:
        objects = orca.host.model().objects()
    except RuntimeError:
        return ()
    return tuple(Part(str(o.name), str(o.input_file or "")) for o in objects)
