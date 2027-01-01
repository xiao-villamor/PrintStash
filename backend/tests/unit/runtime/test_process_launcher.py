"""A backup command never outlives the process that started it, nor dumps its memory.

The launcher replaces itself with the command, so every step before that must either
hold or end the process with a status its supervisor recognises.
"""

from __future__ import annotations

import ctypes
import os
import resource
import signal
from types import SimpleNamespace

import pytest

from app.runtime import process_launcher as launcher

PARENT = 4321


class Host:
    """What the launcher asked of the operating system."""

    def __init__(self) -> None:
        self.death_signal: tuple[int, ...] | None = None
        self.limits: list[tuple[int, tuple[int, int]]] = []
        self.command: tuple[str, list[str]] | None = None
        self.prctl_status = 0

    def prctl(self, *arguments: int) -> int:
        self.death_signal = arguments
        return self.prctl_status

    def execve(self, path: str, arguments: list[str], environment: object) -> None:
        self.command = (path, arguments)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Host:
    host = Host()

    def leave(status: int) -> None:
        raise SystemExit(status)

    monkeypatch.setattr(
        ctypes, "CDLL", lambda *_args, **_kwargs: SimpleNamespace(prctl=host.prctl)
    )
    monkeypatch.setattr(os, "getppid", lambda: PARENT)
    monkeypatch.setattr(os, "_exit", leave)
    monkeypatch.setattr(os, "execve", host.execve)
    monkeypatch.setattr(
        resource, "setrlimit", lambda kind, limits: host.limits.append((kind, limits))
    )
    return host


class TestMain:
    def test_becomes_the_command_tied_to_its_parent(self, host: Host) -> None:
        launcher.main(str(PARENT), "/bin/rustic", "snapshots", "--json")

        assert host.command == ("/bin/rustic", ["/bin/rustic", "snapshots", "--json"])
        assert host.death_signal == (
            launcher.PR_SET_PDEATHSIG,
            signal.SIGKILL,
            0,
            0,
            0,
        )
        assert host.limits == [(resource.RLIMIT_CORE, (0, 0))]

    def test_refuses_without_the_parent_signal(self, host: Host) -> None:
        host.prctl_status = -1

        with pytest.raises(SystemExit) as left:
            launcher.main(str(PARENT), "/bin/rustic")

        assert left.value.code == launcher.LAUNCH_FAILED
        assert host.command is None

    def test_refuses_when_its_parent_is_already_gone(self, host: Host) -> None:
        with pytest.raises(SystemExit) as left:
            launcher.main(str(PARENT + 1), "/bin/rustic")

        assert left.value.code == launcher.LAUNCH_FAILED
        assert host.command is None

    def test_reports_a_command_that_cannot_start(
        self, host: Host, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*_arguments: object) -> None:
            raise PermissionError

        monkeypatch.setattr(os, "execve", refuse)

        with pytest.raises(SystemExit) as left:
            launcher.main(str(PARENT), "/bin/rustic")

        assert left.value.code == launcher.LAUNCH_FAILED
