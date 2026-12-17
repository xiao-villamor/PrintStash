"""How busy the machine running PrintStash is: its load, memory and uptime.

Every figure describes the whole host, never only this process or its
container: the administrator asks whether the machine has room, and a
container's quota would hide the other services sharing it. Each figure is
read from the kernel on request, so the answer holds no state between calls.
A platform that does not report a figure leaves it out rather than guessing.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field

_PROC = Path("/proc")


class LoadAverage(BaseModel):
    """Runnable tasks averaged over the last one, five and fifteen minutes."""

    one: float = Field(ge=0)
    five: float = Field(ge=0)
    fifteen: float = Field(ge=0)


class MemoryUse(BaseModel):
    """Memory in use, not counting what the kernel would give back on demand."""

    used_bytes: int = Field(ge=0)
    total_bytes: int = Field(gt=0)


class HostLoad(BaseModel):
    cpus: int = Field(gt=0)
    load: LoadAverage | None
    memory: MemoryUse | None
    uptime_seconds: float | None = Field(ge=0)


def _load() -> LoadAverage | None:
    try:
        one, five, fifteen = os.getloadavg()
    except OSError, AttributeError:  # Windows has no load average.
        return None
    return LoadAverage(one=one, five=five, fifteen=fifteen)


def _memory(proc: Path) -> MemoryUse | None:
    fields: dict[str, int] = {}
    try:
        for line in (proc / "meminfo").read_text().splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemTotal", "MemAvailable"):
                fields[name] = int(rest.split()[0]) * 1024
    except OSError, ValueError, IndexError:
        return None
    total = fields.get("MemTotal")
    available = fields.get("MemAvailable")
    if not total or available is None:
        return None
    return MemoryUse(used_bytes=max(0, total - available), total_bytes=total)


def _uptime(proc: Path) -> float | None:
    try:
        return max(0.0, float((proc / "uptime").read_text().split()[0]))
    except OSError, ValueError, IndexError:
        return None


def host_load(proc: Path = _PROC) -> HostLoad:
    return HostLoad(
        cpus=os.cpu_count() or 1,
        load=_load(),
        memory=_memory(proc),
        uptime_seconds=_uptime(proc),
    )
