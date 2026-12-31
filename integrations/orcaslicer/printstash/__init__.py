"""PrintStash inside OrcaSlicer 2.5: a tab, and a step that sees every export.

Orca calls these classes from its window thread, its slicing thread and its
plugin loader. Three rules follow. The slicing step must never call Orca's UI,
raise, or wait for the network. Network permission can only be asked for on the
window thread. Preset changes must come from any other thread. The reasons are in
``docs/adr/0041-orcaslicer-plugin.md``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable
from pathlib import Path

import orca

from .orca_text import join_values, split_values
from .outbox import Export, State
from .page import notice, render
from .server import ServerError, parse_address
from .service import Service, Settings

NAME = "PrintStash"
STEP_NAME = "Save to PrintStash"
"""Orca remembers which capabilities are on by name alone, so this one differs."""
_HOOK = "slicing_pipeline_plugin"
_HERE = Path(__file__).parent


class Desk:
    """Joins the tab, the slicing step and the service of one loaded plugin."""

    def __init__(self) -> None:
        self.page: PrintStashPage | None = None
        self.service: Service | None = None
        self.language = "en"

    def open(self, page: PrintStashPage) -> None:
        self.page = page
        folder = Path(orca.host.plugin.storage()) / "outbox"
        self.service = Service(folder, Settings.read(page.stored()), self)
        self.service.start()

    def close(self) -> None:
        if self.service is not None:
            self.service.stop()
        self.page = self.service = None

    def save_settings(self, settings: dict[str, object]) -> bool:
        return self.page is not None and self.page.save_config(json.dumps(settings))

    def changed(self) -> None:
        page, service = self.page, self.service
        if page is not None and service is not None:
            page.post_message(self._snapshot(service))

    def saved(self, export: Export) -> None:
        level = orca.host.ui.NotificationLevel.RegularNotificationLevel
        self._tell(level, "notice.saved", export, lambda: self.view(export.model_id))

    def failed(self, export: Export) -> None:
        waiting = export.state is not State.FAILED
        level = orca.host.ui.NotificationLevel.WarningNotificationLevel
        self._tell(level, "notice.waiting" if waiting else "notice.failed", export)

    def _tell(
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
            "exports": [
                {
                    "id": export.id,
                    "name": export.name,
                    "size": export.size,
                    "created": export.created,
                    "state": export.state,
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

    def keep_permission(self) -> None:
        """Orca forgets what the user allowed each time a plugin is installed."""
        if self.service is not None and self.service.settings.connected:
            try:
                _allow(self.service.settings.url)
            except PermissionError:
                pass

    def keep_step(self) -> None:
        """Orca runs a slicing step only when the preset in use names it."""
        service = self.service
        if (
            service is not None
            and service.settings.connected
            and service.settings.saving
        ):
            self._set_step(True)

    def save_exports(self, on: bool) -> None:
        if self.service is not None:
            self.service.save_exports(on)
            self._set_step(on)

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

        _in_background(change)

    def view(self, model_id: int | None) -> bool:
        """Show PrintStash without leaving the tab.

        On Linux every Orca window forgets its cookies when it closes, so
        PrintStash would ask to sign in each time. The user's browser does not.
        """
        if self.service is None:
            return False
        url = self.service.settings.url + (f"/models/{model_id}" if model_id else "/")
        if sys.platform == "linux" and _open_in_browser(url):
            return True
        target = json.dumps(url).replace("<", "\\u003c")
        orca.host.ui.create_window(
            f"<script>location.replace({target})</script>", NAME, 1280, 860
        )
        return True


desk = Desk()


def _in_background(work: Callable[[], object]) -> None:
    threading.Thread(target=work, name="printstash-task", daemon=True).start()


def _open_in_browser(url: str) -> bool:
    """False without a browser, or when the user did not allow it."""
    environment = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
    try:
        browser = subprocess.Popen(
            ("xdg-open", url),
            env=environment,
            start_new_session=True,
        )
    except OSError:
        return False
    _in_background(browser.wait)
    return True


def _allow(url: str) -> None:
    """Ask for the server's host now, while Orca can show the question."""
    try:
        address = parse_address(url)
    except ServerError:
        return
    sys.audit("http.client.connect", None, address.host, address.port)


class _Capability:
    def has_config_ui(self) -> bool:
        return True

    def get_config_ui(self) -> str:
        return (_HERE / "settings.html").read_text(encoding="utf-8")


class PrintStashPage(_Capability, orca.pages.PagesPluginCapabilityBase):
    def get_name(self) -> str:
        return NAME

    def on_load(self) -> None:
        desk.open(self)

    def on_unload(self) -> None:
        desk.close()

    def stored(self) -> object:
        return json.loads(self.get_config())

    def get_icon(self) -> str:
        desk.keep_permission()
        desk.keep_step()
        return str(_HERE / "icon.svg")

    def get_ui(self) -> str:
        return render(desk.read_language())

    def on_lifecycle_event(self, event: object, ctx: object) -> None:
        service = desk.service
        if service is None:
            return
        if event in {
            orca.LifecycleEvent.PrintJobStarted,
            orca.LifecycleEvent.SendJobStarted,
        }:
            service.print_sent(ctx.name)
        elif event in {
            orca.LifecycleEvent.PresetSelected,
            orca.LifecycleEvent.ProjectOpened,
            orca.LifecycleEvent.NewProject,
        }:
            desk.keep_step()

    def on_message(self, request: object) -> None:
        service = desk.service
        if service is None or not isinstance(request, dict):
            return

        def text(name: str) -> str:
            value = request.get(name)
            return value.strip() if isinstance(value, str) else ""

        match request.get("type"):
            case "refresh":
                desk.keep_step()
            case "connect":
                try:
                    _allow(text("url"))
                except PermissionError:
                    self.post_message({"type": "denied"})
                    return
                password = request.get("password")
                _in_background(
                    lambda: service.connect(
                        text("url"),
                        text("username"),
                        password if isinstance(password, str) else "",
                        text("key"),
                    )
                )
                return
            case "disconnect":
                service.disconnect()
            case "saving":
                desk.save_exports(request.get("on") is True)
            case "collections":
                query = text("query")
                _in_background(lambda: self._search(service, query))
            case "collection":
                service.choose_collection(text("path"), text("label"))
            case "retry":
                try:
                    _allow(service.settings.url)
                except PermissionError:
                    return
                service.retry(text("id"))
            case "remove":
                service.remove(text("id"))
            case "view":
                export = service.outbox.get(text("id"))
                desk.view(export.model_id if export else None)
        desk.changed()

    def _search(self, service: Service, query: str) -> None:
        try:
            found = service.server().collections(query)
        except ServerError as error:
            self.post_message(
                {"type": "collections", "query": query, "problem": error.problem}
            )
            return
        items = [{"path": c.path, "label": c.label} for c in found]
        self.post_message({"type": "collections", "query": query, "items": items})


class PrintStashExport(_Capability, orca.slicing.SlicingPipelineCapabilityBase):
    def get_name(self) -> str:
        return STEP_NAME

    def execute(self, ctx: object) -> object:
        if ctx.step != orca.slicing.Step.psGCodePostProcess:
            return orca.ExecutionResult.skipped()
        try:
            service = desk.service
            if service is None or not service.settings.connected:
                return orca.ExecutionResult.skipped("PrintStash is not connected")
            if not service.settings.saving:
                return orca.ExecutionResult.skipped(
                    "Saving is off in the PrintStash tab"
                )
            source = Path(ctx.gcode_path)
            if Path(ctx.output_name) == source:
                service.sliced(source, _sliced_name(ctx))
            else:
                service.export(source, ctx.output_name)
            return orca.ExecutionResult.success("Queued for PrintStash")
        except Exception:  # noqa: BLE001 - a failure here would abort the export
            traceback.print_exc()
            return orca.ExecutionResult.skipped("PrintStash could not copy the file")


def _sliced_name(ctx: object) -> str:
    with open(ctx.gcode_path, encoding="utf-8", errors="replace") as gcode:
        for line in gcode:
            if line.startswith("; printing object "):
                name = line.removeprefix("; printing object ").split(" id:")[0]
                return Path(name.strip()).stem + ".gcode"
    return "Bambu.gcode"


@orca.plugin
class PrintStashPlugin(orca.base):
    def register_capabilities(self) -> None:
        orca.request_permissions(threading=True)
        orca.register_capability(PrintStashPage)
        orca.register_capability(PrintStashExport)
