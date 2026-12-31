"""PrintStash inside OrcaSlicer 2.5: a tab, a panel, and a step that sees every export.

Orca calls these classes from its window thread, its slicing thread and its
plugin loader. Three rules follow. The slicing step must never call Orca's UI,
raise, or wait for the network. Permissions can only be asked for on the
window thread. Preset changes must come from any other thread. The reasons are in
``docs/adr/0041-orcaslicer-plugin.md``.
"""

from __future__ import annotations

import json
import traceback
from pathlib import Path

import orca

from . import launch
from .desk import NAME, STEP_NAME, Desk
from .page import render
from .server import ServerError
from .service import Service

_HERE = Path(__file__).parent
_PLATE_EVENTS = frozenset(
    {
        orca.LifecycleEvent.ObjectAdded,
        orca.LifecycleEvent.ObjectDeleted,
        orca.LifecycleEvent.ObjectChanged,
        orca.LifecycleEvent.ObjectRenamed,
        orca.LifecycleEvent.ProjectOpened,
        orca.LifecycleEvent.NewProject,
        orca.LifecycleEvent.SlicingJobComplete,
    }
)
_PRESET_EVENTS = frozenset(
    {
        orca.LifecycleEvent.PresetSelected,
        orca.LifecycleEvent.ProjectOpened,
        orca.LifecycleEvent.NewProject,
    }
)
_PRINT_EVENTS = frozenset(
    {
        orca.LifecycleEvent.PrintJobStarted,
        orca.LifecycleEvent.SendJobStarted,
    }
)

_SWITCHES = frozenset({"saving", "projects", "panel", "tip"})

desk = Desk()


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
        desk.look_up()
        return str(_HERE / "icon.svg")

    def get_ui(self) -> str:
        return render("page.html", desk.read_language())

    def on_lifecycle_event(self, event: object, ctx: object) -> None:
        """Only the print events come from another thread than the window's.

        Orca makes a new object for each event, so ``is`` never finds one.
        """
        if event in _PRINT_EVENTS:
            desk.print_sent(ctx.name)
        if event == orca.LifecycleEvent.SlicingJobComplete:
            desk.copy_projects(exported=ctx.code == orca.LifecycleEvtCode.Ok)
        if event in _PLATE_EVENTS:
            desk.plate_changed()
        if event in _PRESET_EVENTS:
            desk.keep_step()

    def on_message(self, request: object) -> None:
        service = desk.service
        if service is None or not isinstance(request, dict):
            return

        def text(name: str) -> str:
            value = request.get(name)
            return value.strip() if isinstance(value, str) else ""

        def number(name: str) -> int:
            value = request.get(name)
            return value if isinstance(value, int) else 0

        match request.get("type"):
            case "refresh":
                desk.keep_step()
                desk.plate_changed()
            case "connect":
                if not desk.allow(text("url")):
                    self.post_message({"type": "denied"})
                    return
                password = request.get("password")
                launch.in_background(
                    lambda: service.connect(
                        text("url"),
                        text("username"),
                        password if isinstance(password, str) else "",
                        text("key"),
                    )
                )
                return
            case "disconnect":
                desk.close_panel()
                service.disconnect()
            case "switch" if text("name") in _SWITCHES:
                desk.switch(text("name"), request.get("on") is True)
            case "collections":
                query = text("query")
                launch.in_background(lambda: self._search(service, query))
            case "collection":
                service.choose_collection(text("path"), text("label"))
            case "models":
                desk.allow(service.settings.url)
                desk.find_models(text("query"), number("count"), desk.tell_page)
                return
            case "add":
                desk.allow(service.settings.url)
                desk.add_to_plate(number("id"), number("file"), desk.tell_page)
                return
            case "errand":
                desk.run_errand(text("token"))
                return
            case "retry":
                if not desk.allow(service.settings.url):
                    return
                service.retry(text("id"))
            case "remove":
                service.remove(text("id"))
            case "view":
                export = service.outbox.get(text("id"))
                desk.view(export.model_id if export else number("model") or None)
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
