"""The tab and the slicing step obey OrcaSlicer's rules, not only their own.

Orca runs the step inside the export: an exception there aborts the user's export. It
forgets permissions whenever a plugin is installed, and runs the step only when the
process preset names it, so the plugin has to restore both by itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fakes.orca_host import (
    LifecycleEvent,
    NotificationLevel,
    Step,
    slicing_context,
)

STEP = '"Save to PrintStash"'
CONNECTED = json.dumps(
    {"url": "http://nas:3000", "username": "ana", "api_key": "private-key"}
)


@pytest.fixture
def connected(orca):
    orca.config = CONNECTED
    return orca


@pytest.fixture
def browser(tmp_path: Path, monkeypatch) -> Path:
    """The program Linux opens links with; what it was given ends up in the file."""
    opened = tmp_path / "opened"
    program = tmp_path / "bin" / "xdg-open"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\necho "$1$LD_LIBRARY_PATH" > "{opened}"\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent))
    monkeypatch.setattr("sys.platform", "linux")
    return opened


class TestTab:
    def test_opens_connected_after_a_restart(self, connected):
        page, _ = connected.open()

        page.on_message({"type": "refresh"})

        state = connected.last_message()
        assert (state["connected"], state["username"]) == (True, "ana")

    def test_never_shows_the_key(self, connected):
        page, _ = connected.open()

        page.on_message({"type": "refresh"})

        assert "private-key" not in json.dumps(connected.last_message())

    def test_speaks_the_language_of_orca(self, orca):
        orca.language = "es"
        page, _ = orca.open()

        assert '<html lang="es">' in page.get_ui()

    def test_gives_orca_an_icon_that_exists(self, orca):
        page, _ = orca.open()

        assert Path(page.get_icon()).is_file()

    @pytest.mark.parametrize(
        "message",
        [
            pytest.param("refresh", id="text"),
            pytest.param(None, id="nothing"),
            pytest.param({"type": "unknown"}, id="unknown"),
            pytest.param({"type": "retry", "id": 5}, id="wrong-type"),
            pytest.param(
                {"type": "switch", "name": "api_key", "on": False}, id="not-a-switch"
            ),
        ],
    )
    def test_ignores_a_message_it_does_not_know(self, connected, message):
        page, _ = connected.open()

        page.on_message(message)

        assert connected.config == CONNECTED

    def test_says_so_when_the_user_denies_the_connection(self, orca):
        orca.allows = False
        page, _ = orca.open()

        page.on_message({"type": "connect", "url": "nas:3000", "key": "key"})

        assert orca.last_message("denied") == {"type": "denied"}

    def test_removes_an_export(self, connected, gcode):
        page, step = connected.open()
        step.execute(slicing_context(gcode, "cube.gcode"))
        export = connected.last_message()["exports"][0]

        page.on_message({"type": "remove", "id": export["id"]})

        assert connected.last_message()["exports"] == []


class TestPermission:
    def test_asks_again_after_an_update_of_the_plugin(self, connected):
        page, _ = connected.open()

        page.get_icon()

        assert connected.asked == ["nas"]

    def test_does_not_ask_before_there_is_a_server(self, orca):
        page, _ = orca.open()

        page.get_icon()

        assert orca.asked == []

    def test_opens_the_tab_when_the_user_says_no(self, connected):
        connected.allows = False
        page, _ = connected.open()

        assert page.get_icon().endswith("icon.svg")


class TestSaveExports:
    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param("", STEP, id="no-steps"),
            pytest.param("Dimmer", f"Dimmer;{STEP}", id="keeps-other-plugins"),
            pytest.param(STEP, STEP, id="already-there"),
        ],
    )
    def test_adds_its_step_to_the_preset_at_startup(self, connected, before, after):
        connected.steps = before
        page, _ = connected.open()

        page.get_icon()

        assert connected.steps == after

    @pytest.mark.parametrize(
        "event",
        [
            LifecycleEvent.PresetSelected,
            LifecycleEvent.ProjectOpened,
            LifecycleEvent.NewProject,
        ],
        ids=lambda event: event.name,
    )
    def test_adds_its_step_to_the_next_preset(self, connected, event):
        page, _ = connected.open()

        page.on_lifecycle_event(event, None)

        assert connected.steps == STEP

    def test_leaves_the_preset_alone_until_connected(self, orca):
        page, _ = orca.open()

        page.get_icon()

        assert orca.steps == ""

    def test_removes_only_its_own_step_when_turned_off(self, connected):
        connected.steps = f"Dimmer;{STEP}"
        page, _ = connected.open()

        page.on_message({"type": "switch", "name": "saving", "on": False})

        assert connected.steps == "Dimmer"

    def test_stays_off_after_a_restart(self, connected):
        page, _ = connected.open()
        page.on_message({"type": "switch", "name": "saving", "on": False})
        connected.plugin.desk.close()
        connected.capabilities.clear()

        page, _ = connected.open()
        page.get_icon()

        assert connected.steps == ""


class TestView:
    def test_opens_the_browser_of_a_linux_desktop(self, connected, browser):
        page, _ = connected.open()

        page.on_message({"type": "view", "id": ""})

        assert browser.read_text() == "http://nas:3000/\n"

    def test_hides_the_libraries_of_orca_from_the_browser(
        self, connected, browser, monkeypatch
    ):
        monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/orca/lib")
        page, _ = connected.open()

        page.on_message({"type": "view", "id": ""})

        assert "/opt/orca/lib" not in browser.read_text()

    def test_uses_a_window_without_a_browser(self, connected, tmp_path, monkeypatch):
        monkeypatch.setenv("PATH", str(tmp_path))
        monkeypatch.setattr("sys.platform", "linux")
        page, _ = connected.open()

        page.on_message({"type": "view", "id": ""})

        assert '"http://nas:3000/"' in connected.windows[0]

    @pytest.mark.parametrize("platform", ["win32", "darwin"], ids=str)
    def test_uses_a_window_where_it_stays_signed_in(
        self, connected, browser, monkeypatch, platform
    ):
        monkeypatch.setattr("sys.platform", platform)
        page, _ = connected.open()

        page.on_message({"type": "view", "id": ""})

        assert not browser.exists()
        assert len(connected.windows) == 1


class TestExport:
    def test_keeps_a_copy_of_the_export(self, connected, gcode):
        _, step = connected.open()

        result = step.execute(slicing_context(gcode, "/home/ana/cube.gcode"))

        export = connected.last_message()["exports"][0]
        assert result.status == "success"
        assert (export["name"], export["state"]) == ("cube.gcode", "waiting")

    def test_holds_a_bambu_slice_until_it_is_wanted(self, connected, gcode):
        _, step = connected.open()

        step.execute(slicing_context(gcode, str(gcode)))

        export = connected.last_message()["exports"][0]
        assert (export["name"], export["state"]) == ("bracket.gcode", "sliced")

    @pytest.mark.parametrize(
        "event",
        [LifecycleEvent.PrintJobStarted, LifecycleEvent.SendJobStarted],
        ids=lambda event: event.name,
    )
    def test_saves_a_bambu_slice_that_is_printed(self, connected, gcode, event):
        page, step = connected.open()
        step.execute(slicing_context(gcode, str(gcode)))

        page.on_lifecycle_event(event, type("Job", (), {"name": "Bracket"}))

        assert connected.last_message()["exports"][0]["name"] == "Bracket.gcode"

    def test_ignores_the_other_steps_of_a_slice(self, connected, gcode):
        _, step = connected.open()

        result = step.execute(slicing_context(gcode, "cube.gcode", Step.posSlice))

        assert result.status == "skipped"

    def test_keeps_nothing_without_a_connection(self, orca, gcode):
        _, step = orca.open()

        assert step.execute(slicing_context(gcode, "cube.gcode")).status == "skipped"

    def test_keeps_nothing_while_turned_off(self, connected, gcode):
        page, step = connected.open()
        page.on_message({"type": "switch", "name": "saving", "on": False})

        step.execute(slicing_context(gcode, "cube.gcode"))

        assert connected.last_message()["exports"] == []

    def test_lets_the_export_finish_when_the_copy_fails(self, connected, tmp_path):
        _, step = connected.open()

        result = step.execute(slicing_context(tmp_path / "gone.gcode", "cube.gcode"))

        assert result.status == "skipped"


class TestNotice:
    def test_links_a_saved_export_to_its_model(self, connected, browser, gcode):
        connected.open()
        desk = connected.plugin.desk
        export = desk.service.export(gcode, "cube.gcode")

        desk.saved(desk.service.outbox.update(export.id, model_id=7))
        connected.notifications[0].action()

        assert browser.read_text() == "http://nas:3000/models/7\n"

    def test_warns_about_an_export_that_waits(self, connected, gcode):
        connected.open()
        desk = connected.plugin.desk

        desk.failed(desk.service.export(gcode, "cube.gcode"))

        warning = connected.notifications[0]
        assert warning.level is NotificationLevel.WarningNotificationLevel
        assert "cube.gcode is kept" in warning.text
