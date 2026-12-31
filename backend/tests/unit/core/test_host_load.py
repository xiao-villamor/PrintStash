"""The host's load reading reports what the kernel says and omits what it cannot read.

Each figure is read from files the test writes, so a runner's own load or a
platform without `/proc` cannot decide the outcome.
"""

from pathlib import Path

import pytest

from app.core import host_load as module
from app.core.host_load import LoadAverage, MemoryUse, host_load

MEMINFO = (
    "MemTotal:       16384000 kB\nMemFree:  1000 kB\nMemAvailable:    4096000 kB\n"
)


def _proc(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return tmp_path


class TestHostLoad:
    def test_reports_what_the_kernel_says(self, tmp_path, monkeypatch):
        monkeypatch.setattr(module.os, "getloadavg", lambda: (1.5, 1.0, 0.5))
        monkeypatch.setattr(module.os, "cpu_count", lambda: 8)
        proc = _proc(tmp_path, {"meminfo": MEMINFO, "uptime": "3600.25 7200.00\n"})

        reading = host_load(proc)

        assert reading.cpus == 8
        assert reading.load == LoadAverage(one=1.5, five=1.0, fifteen=0.5)
        # Used memory leaves out what the kernel reports as available.
        assert reading.memory == MemoryUse(
            used_bytes=(16384000 - 4096000) * 1024, total_bytes=16384000 * 1024
        )
        assert reading.uptime_seconds == 3600.25

    @pytest.mark.parametrize(
        "meminfo",
        [None, "MemTotal: 16384000 kB\n", "MemTotal: lots kB\nMemAvailable: 1 kB\n"],
        ids=["absent", "no-available", "unreadable"],
    )
    def test_omits_memory_it_cannot_read(self, tmp_path, meminfo):
        proc = _proc(tmp_path, {} if meminfo is None else {"meminfo": meminfo})

        assert host_load(proc).memory is None

    def test_omits_what_the_platform_does_not_report(self, tmp_path, monkeypatch):
        def no_load():
            raise OSError("no load average")

        monkeypatch.setattr(module.os, "getloadavg", no_load)
        monkeypatch.setattr(module.os, "cpu_count", lambda: None)

        reading = host_load(tmp_path)

        assert reading.load is None
        assert reading.uptime_seconds is None
        # An unknown count still divides the load by one CPU rather than zero.
        assert reading.cpus == 1
