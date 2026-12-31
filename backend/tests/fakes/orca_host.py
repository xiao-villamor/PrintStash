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
from typing import Any

from tests.paths import REPO_ROOT

PACKAGE = REPO_ROOT / "integrations/orcaslicer/printstash"
MODULE = "orcaslicer_plugin"
HOOK = "slicing_pipeline_plugin"


class Step(Enum):
    posSlice = auto()
    psGCodePostProcess = auto()


class LifecycleEvent(Enum):
    PresetSelected = auto()
    ProjectOpened = auto()
    NewProject = auto()
    PrintJobStarted = auto()
    SendJobStarted = auto()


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
class OrcaHost:
    """One installation: what Orca keeps, and what the plugin made it show."""

    storage: Path
    config: str = "{}"
    language: str = "en"
    steps: str = ""
    """The plugin steps of the process preset in use, as Orca writes them."""
    allows: bool = True
    """What the user answers when Orca asks for a permission."""
    keeps_settings: bool = True
    granted: set[str] = field(default_factory=set)
    """The hosts the user already allowed."""
    asked: list[str] = field(default_factory=list)
    messages: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    notifications: list[Notification] = field(default_factory=list)
    windows: list[str] = field(default_factory=list)
    capabilities: list[type] = field(default_factory=list)
    plugin: ModuleType = field(init=False)

    def last_message(self, kind: str = "state") -> dict[str, Any]:
        """The newest message of a kind; everything older is dropped."""
        found = None
        while not self.messages.empty():
            message = self.messages.get_nowait()
            if message["type"] == kind:
                found = message
        assert found is not None, f"the plugin posted no {kind!r} message"
        return found

    def wait_for(self, reached: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """The first message that satisfies *reached*; fails after ten silent seconds."""
        while True:
            message = self.messages.get(timeout=10)
            if reached(message):
                return message

    def audit(self, event: str, *args: object) -> None:
        """Ask once per host, and only on the thread that can show the question."""
        if event != "http.client.connect" or str(args[1]) in self.granted:
            return
        if threading.current_thread() is threading.main_thread():
            self.asked.append(str(args[1]))
            if self.allows:
                self.granted.add(str(args[1]))
                return
        raise PermissionError("The user did not allow it")

    def open(self) -> tuple[Any, Any]:
        """Load the plugin as Orca does at startup: the tab, then the slicing step."""
        self.plugin.PrintStashPlugin().register_capabilities()
        page, step = (capability() for capability in self.capabilities)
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
                host.messages.put(json.loads(json.dumps(message)))

        class Transaction:
            def set(self, key: str, value: str) -> None:
                assert key == HOOK
                self.value = value

            def commit(self) -> None:
                host.steps = self.value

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
        orca.pages = SimpleNamespace(  # type: ignore[attr-defined]
            PagesPluginCapabilityBase=PagesPluginCapabilityBase
        )
        orca.slicing = SimpleNamespace(  # type: ignore[attr-defined]
            SlicingPipelineCapabilityBase=object, Step=Step
        )
        orca.host = SimpleNamespace(  # type: ignore[attr-defined]
            plugin=SimpleNamespace(storage=lambda: str(host.storage)),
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
            ),
        )
        return orca


def slicing_context(
    gcode: Path, output_name: str, step: Step = Step.psGCodePostProcess
) -> SimpleNamespace:
    """What a slicing step receives when Orca exports or slices a plate."""
    return SimpleNamespace(step=step, gcode_path=str(gcode), output_name=output_name)


@contextmanager
def orca_host(storage: Path, **installation: Any) -> Iterator[OrcaHost]:
    """A running Orca with the shipped plugin imported, and unloaded at the end."""
    host = OrcaHost(storage, **installation)
    outside = sys.modules.get("orca")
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
        for name in [n for n in sys.modules if n.split(".")[0] == MODULE]:
            del sys.modules[name]
        sys.modules.pop("orca", None)
        if outside is not None:
            sys.modules["orca"] = outside
