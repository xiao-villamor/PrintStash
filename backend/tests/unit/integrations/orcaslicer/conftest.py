"""The plugin without its threads, so a test sees the result of what it asked for."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.fakes.orca_host import OrcaHost, orca_host


@pytest.fixture
def orca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[OrcaHost]:
    with orca_host(tmp_path / "plugin_data") as host:

        def at_once(work: Callable[[], object]) -> None:
            work()

        monkeypatch.setattr(host.plugin.launch, "in_background", at_once)
        monkeypatch.setattr(host.plugin.desk, "settle", 0)
        monkeypatch.setattr(host.plugin.desk, "reading", 0)
        monkeypatch.setattr(host.plugin.service.Service, "start", lambda _: None)
        yield host


@pytest.fixture
def gcode(tmp_path: Path) -> Path:
    file = tmp_path / "plate.gcode"
    file.write_text("; printing object bracket.stl id:0 copy 0\nG28\n")
    return file
