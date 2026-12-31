"""OrcaSlicer opens the file in the window that is already there, or the user is told."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def program(tmp_path: Path, monkeypatch, orca):
    """A program that stands for OrcaSlicer and lives for *seconds*."""
    opened = tmp_path / "opened"

    def install(seconds: float = 0) -> Path:
        script = tmp_path / "orca-slicer"
        script.write_text(f'#!/bin/sh\necho "$@" > "{opened}"\nexec sleep {seconds}\n')
        script.chmod(0o755)
        monkeypatch.setattr(orca.plugin.launch, "own_program", lambda: str(script))
        return opened

    return install


class TestOpenInOrca:
    def test_gives_the_file_to_orca(self, orca, program):
        opened = program()
        told: list[bool] = []

        orca.plugin.launch.open_in_orca(
            Path("/a/bracket.stl"), lambda: told.append(True)
        )

        assert opened.read_text() == "/a/bracket.stl -- --single-instance\n"
        assert told == []

    def test_notices_a_second_window(self, orca, program, monkeypatch):
        program(seconds=0.5)
        monkeypatch.setattr(orca.plugin.launch, "SECOND_WINDOW_AFTER", 0.1)
        told: list[bool] = []

        orca.plugin.launch.open_in_orca(
            Path("/a/bracket.stl"), lambda: told.append(True)
        )

        assert told == [True]

    def test_uses_the_application_of_a_mac(self, orca, tmp_path, monkeypatch):
        opened = tmp_path / "opened"
        tool = tmp_path / "bin" / "open"
        tool.parent.mkdir()
        tool.write_text(f'#!/bin/sh\necho "$@" > "{opened}"\n')
        tool.chmod(0o755)
        monkeypatch.setenv("PATH", str(tool.parent))
        monkeypatch.setattr("sys.platform", "darwin")
        inside = "/Applications/OrcaSlicer.app/Contents/Resources/python/bin/python3"
        monkeypatch.setattr("sys.executable", inside)

        orca.plugin.launch.open_in_orca(Path("/a/bracket.stl"), lambda: None)

        assert opened.read_text() == (
            "-a /Applications/OrcaSlicer.app /a/bracket.stl\n"
        )


class TestOwnProgram:
    def test_is_the_running_program_on_linux(self, orca, monkeypatch):
        monkeypatch.setattr("sys.platform", "linux")

        assert Path(orca.plugin.launch.own_program()).is_file()
