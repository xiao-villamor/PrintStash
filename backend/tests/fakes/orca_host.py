"""OrcaSlicer as its plugins see it, outside its window.

Only the embedded ``orca`` module is stood in for; the plugin, its files, its threads
and its HTTP requests are the shipped ones. The names and the rules follow OrcaSlicer
2.5.5: ``src/slic3r/plugin`` and ``resources/web/include/orca``. Orca hands messages
over already decoded, keeps the settings as text, and answers a permission through an
audit hook that raises ``PermissionError`` without an error number.

This cannot verify Orca's loader, its dialogs or the web view.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import queue
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

from tests.factories.revision_projects import project_bytes
from tests.paths import REPO_ROOT

PACKAGE = REPO_ROOT / "integrations/orcaslicer/printstash"
MODULE = "orcaslicer_plugin"
HOOK = "slicing_pipeline_plugin"
PROJECT = project_bytes()


def in_window_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def called_by_the_plugin() -> bool:
    """Orca judges its plugins, not the rest of the program."""
    return any(
        str(frame.frame.f_globals.get("__name__")).startswith(MODULE)
        for frame in inspect.stack(context=0)
    )


class Step(Enum):
    posSlice = auto()
    psGCodePostProcess = auto()


@dataclass(frozen=True)
class LifecycleEvent:
    """Orca makes a new object for every event: equal ones are never the same one."""

    name: str

    PresetSelected: ClassVar[LifecycleEvent]
    ProjectOpened: ClassVar[LifecycleEvent]
    NewProject: ClassVar[LifecycleEvent]
    PrintJobStarted: ClassVar[LifecycleEvent]
    SendJobStarted: ClassVar[LifecycleEvent]
    ObjectAdded: ClassVar[LifecycleEvent]
    ObjectDeleted: ClassVar[LifecycleEvent]
    ObjectChanged: ClassVar[LifecycleEvent]
    ObjectRenamed: ClassVar[LifecycleEvent]
    SlicingJobComplete: ClassVar[LifecycleEvent]


for _event in LifecycleEvent.__annotations__:
    if _event != "name":
        setattr(LifecycleEvent, _event, LifecycleEvent(_event))


class LifecycleEvtCode(Enum):
    Ok = auto()
    Error = auto()
    Warn = auto()


class NotificationLevel(Enum):
    RegularNotificationLevel = auto()
    WarningNotificationLevel = auto()


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    message: str

    @classmethod
    def success(cls, message: str = "") -> ExecutionResult:
        return cls("success", message)

    @classmethod
    def skipped(cls, message: str = "") -> ExecutionResult:
        return cls("skipped", message)


@dataclass(frozen=True)
class Notification:
    level: NotificationLevel
    text: str
    link: str
    action: Callable[[], object] | None


@dataclass
class DockPanel:
    """The panel beside the plate, as the plugin and its user see it."""

    html: str
    on_message: Callable[[object], None]
    on_close: Callable[[], None]
    is_open: bool = True
    messages: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)

    def post(self, message: object) -> None:
        self.messages.put(json.loads(json.dumps(message)))

    def close(self) -> None:
        """Orca tells the plugin whoever closes it, the user or the plugin."""
        if self.is_open:
            self.is_open = False
            self.on_close()

    def last(self, kind: str = "plate") -> dict[str, Any]:
        """The newest message of a kind; everything older is dropped."""
        return newest(self.messages, kind)


def newest(messages: queue.Queue[dict[str, Any]], kind: str) -> dict[str, Any]:
    found = None
    while not messages.empty():
        message = messages.get_nowait()
        if message["type"] == kind:
            found = message
    assert found is not None, f"the plugin posted no {kind!r} message"
    return found


@dataclass
class OrcaHost:
    """One installation: what Orca keeps, and what the plugin made it show."""

    storage: Path
    config: str = "{}"
    language: str = "en"
    steps: str = ""
    """The plugin steps of the process preset in use, as Orca writes them."""
    allows: bool = True
    """What the user answers when Orca asks for a permission."""
    allows_programs: bool = True
    """What the user answers when the plugin wants to start a program."""
    keeps_settings: bool = True
    copies_projects: bool = True
    granted: set[str] = field(default_factory=set)
    """The hosts the user already allowed."""
    asked: list[str] = field(default_factory=list)
    messages: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    notifications: list[Notification] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)
    capabilities: list[type] = field(default_factory=list)
    plate: list[SimpleNamespace] = field(default_factory=list)
    panels: list[DockPanel] = field(default_factory=list)
    errands: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    """What the plugin asked its pages to send back."""
    page: Any = None
    plugin: ModuleType = field(init=False)

    def last_message(self, kind: str = "state") -> dict[str, Any]:
        """The newest message of a kind; everything older is dropped."""
        return newest(self.messages, kind)

    def fire(
        self, name: str, code: LifecycleEvtCode = LifecycleEvtCode.Ok, about: str = ""
    ) -> None:
        self.page.on_lifecycle_event(
            LifecycleEvent(name), SimpleNamespace(name=about, code=code)
        )

    def put_on_plate(self, name: str, input_file: Path | str = "") -> None:
        self.plate.append(SimpleNamespace(name=name, input_file=str(input_file)))
        self.fire("ObjectAdded")

    def answer_errand(self) -> None:
        """What the script of a page does: send the token back at once."""
        self.page.on_message(self.errands.get(timeout=10))

    def wait_for(self, reached: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """The first message that satisfies *reached*; fails after ten silent seconds."""
        while True:
            message = self.messages.get(timeout=10)
            if reached(message):
                return message

    def audit(self, event: str, *args: object) -> None:
        """Ask once per host, and only on the thread that can show the question."""
        if event == "subprocess.Popen" and called_by_the_plugin():
            if self.allows_programs and in_window_thread():
                return
            raise PermissionError("The user did not allow it")
        if event != "http.client.connect" or str(args[1]) in self.granted:
            return
        if in_window_thread():
            self.asked.append(str(args[1]))
            if self.allows:
                self.granted.add(str(args[1]))
                return
        raise PermissionError("The user did not allow it")

    def open(self) -> tuple[Any, Any]:
        """Load the plugin as Orca does at startup: the tab, then the slicing step."""
        self.plugin.PrintStashPlugin().register_capabilities()
        page, step = (capability() for capability in self.capabilities)
        self.page = page
        page.on_load()
        return page, step

    def _bindings(self) -> ModuleType:
        host = self

        class PagesPluginCapabilityBase:
            def get_config(self) -> str:
                return host.config

            def save_config(self, config: str) -> bool:
                json.loads(config)
                if host.keeps_settings:
                    host.config = config
                return host.keeps_settings

            def post_message(self, message: object) -> None:
                sent = json.loads(json.dumps(message))
                errand = sent["type"] == "errand"
                (host.errands if errand else host.messages).put(sent)

        class Transaction:
            def set(self, key: str, value: str) -> None:
                assert key == HOOK
                self.value = value

            def commit(self) -> None:
                host.steps = self.value

        def create_dock_panel(html, title, width, height, on_message, on_close, dock):
            host.panels.append(DockPanel(html, on_message, on_close))
            return host.panels[-1]

        def export_3mf_copy(path: str) -> None:
            if not in_window_thread() or not host.copies_projects:
                raise RuntimeError("export_3mf_copy failed")
            Path(path).write_bytes(PROJECT)

        preset = SimpleNamespace(
            config_value=lambda key: host.steps if key == HOOK else None
        )
        orca = ModuleType("orca")
        orca.base = object  # type: ignore[attr-defined]
        orca.plugin = lambda cls: cls  # type: ignore[attr-defined]
        orca.request_permissions = lambda **_: None  # type: ignore[attr-defined]
        orca.register_capability = self.capabilities.append  # type: ignore[attr-defined]
        orca.ExecutionResult = ExecutionResult  # type: ignore[attr-defined]
        orca.LifecycleEvent = LifecycleEvent  # type: ignore[attr-defined]
        orca.LifecycleEvtCode = LifecycleEvtCode  # type: ignore[attr-defined]
        orca.pages = SimpleNamespace(  # type: ignore[attr-defined]
            PagesPluginCapabilityBase=PagesPluginCapabilityBase
        )
        orca.slicing = SimpleNamespace(  # type: ignore[attr-defined]
            SlicingPipelineCapabilityBase=object, Step=Step
        )
        orca.host = SimpleNamespace(  # type: ignore[attr-defined]
            plugin=SimpleNamespace(storage=lambda: str(host.storage)),
            model=lambda: SimpleNamespace(objects=lambda: list(host.plate)),
            plater=lambda: SimpleNamespace(export_3mf_copy=export_3mf_copy),
            app_info=lambda: {"language": host.language},
            preset_bundle=lambda: SimpleNamespace(
                current_process_preset=lambda: preset
            ),
            preset=SimpleNamespace(process=SimpleNamespace(begin_update=Transaction)),
            ui=SimpleNamespace(
                NotificationLevel=NotificationLevel,
                push_notification=lambda *shown: host.notifications.append(
                    Notification(*shown)
                ),
                create_window=lambda html, *_: host.windows.append(html),
                create_dock_panel=create_dock_panel,
            ),
        )
        return orca


def slicing_context(
    gcode: Path, output_name: str, step: Step = Step.psGCodePostProcess
) -> SimpleNamespace:
    """What a slicing step receives when Orca exports or slices a plate."""
    return SimpleNamespace(step=step, gcode_path=str(gcode), output_name=output_name)


def _plugin_modules() -> list[str]:
    return [name for name in sys.modules if name.split(".")[0] in {MODULE, "orca"}]


@contextmanager
def orca_host(storage: Path, **installation: Any) -> Iterator[OrcaHost]:
    """A running Orca with the shipped plugin imported, and unloaded at the end."""
    host = OrcaHost(storage, **installation)
    outside = {name: sys.modules.pop(name) for name in _plugin_modules()}
    sys.modules["orca"] = host._bindings()
    audit = sys.audit
    spec = importlib.util.spec_from_file_location(
        MODULE, PACKAGE / "__init__.py", submodule_search_locations=[str(PACKAGE)]
    )
    assert spec is not None and spec.loader is not None
    host.plugin = sys.modules[MODULE] = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(host.plugin)
        sys.audit = host.audit  # type: ignore[assignment]
        yield host
    finally:
        sys.audit = audit
        host.plugin.desk.close()
        for name in _plugin_modules():
            del sys.modules[name]
        sys.modules.update(outside)
