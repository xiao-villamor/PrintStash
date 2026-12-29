"""Protocols implemented by printer transports and their factories."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from .bambu_feeds import ProjectFeeds
from .history import HistoryPage
from .models import (
    MotionAxis,
    PrinterConfig,
    PrinterControl,
    PrinterLight,
    PrinterSnapshot,
    PrintObjects,
    ProviderCapabilities,
    ProviderId,
    SpeedProfile,
    TuningControl,
)

SnapshotCallback = Callable[[PrinterSnapshot], Awaitable[None]]
MessageObserver = Callable[[Mapping[str, object]], None]


@runtime_checkable
class PrinterClient(Protocol):
    capabilities: ProviderCapabilities

    async def info(self) -> Mapping[str, Any]: ...

    async def server_info(self) -> Mapping[str, Any]: ...

    async def server_config(self) -> Mapping[str, Any]: ...

    async def printer_config(self) -> Mapping[str, Any]: ...

    async def query_snapshot(self) -> PrinterSnapshot: ...

    async def list_files(self) -> list[Mapping[str, Any]]: ...

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> Mapping[str, Any]: ...

    async def delete_file(self, remote_filename: str) -> Mapping[str, Any]: ...

    async def start(self, remote_filename: str) -> Mapping[str, Any]: ...

    async def pause(self) -> Mapping[str, Any]: ...

    async def resume(self) -> Mapping[str, Any]: ...

    async def cancel(self) -> Mapping[str, Any]: ...

    async def run_gcode(self, script: str) -> Mapping[str, Any]: ...

    async def emergency_stop(self) -> Mapping[str, Any]: ...

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None: ...


@runtime_checkable
class MessageSource(Protocol):
    """A printer whose raw messages say more than the status read from them."""

    def observe_messages(self, observer: MessageObserver) -> None: ...


@runtime_checkable
class ProjectPrintClient(Protocol):
    async def start_project(
        self,
        remote_filename: str,
        plate_index: int,
        subtask_id: str,
        *,
        feeds: ProjectFeeds | None = None,
        on_validated: Callable[[dict[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class ArtifactCaptureClient(Protocol):
    async def download_artifact(
        self, remote_path: str, destination: Path, *, max_bytes: int
    ) -> None: ...


@runtime_checkable
class PrintHistoryClient(Protocol):
    """A printer that keeps its own record of finished runs.

    ``print_history`` returns at most ``limit`` finished runs that started
    strictly after ``since`` (all of them when ``since`` is None), oldest
    first, so a caller continues from the last run's start without reading it
    again. Implementations read only; they never alter the printer's history.
    """

    async def print_history(
        self, *, since: datetime | None, limit: int
    ) -> HistoryPage: ...


@runtime_checkable
class MachineControlClient(Protocol):
    async def home(self, axes: tuple[MotionAxis, ...]) -> Mapping[str, Any]: ...

    async def jog(self, axis: MotionAxis, distance: float) -> Mapping[str, Any]: ...

    async def extrude(self, distance: float) -> Mapping[str, Any]: ...

    async def tune(
        self, control: TuningControl, percent: float
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class LightClient(Protocol):
    """A printer whose lights can be switched, each by its own name."""

    async def set_light(self, light: PrinterLight, on: bool) -> Mapping[str, Any]: ...


@runtime_checkable
class SpeedProfileClient(Protocol):
    """A printer that prints at one of a few named speeds, not at a percentage."""

    async def set_speed_profile(self, profile: SpeedProfile) -> Mapping[str, Any]: ...


@runtime_checkable
class ObjectSkipClient(Protocol):
    """A printer that can leave out one object of its print, for good."""

    async def print_objects(self) -> PrintObjects: ...

    async def skip_object(
        self, name: str, filename: str, started_at: datetime | None
    ) -> Mapping[str, Any]: ...


CONTROL_CLIENTS: Mapping[PrinterControl, type] = MappingProxyType(
    {
        PrinterControl.LIGHT: LightClient,
        PrinterControl.SPEED_PROFILE: SpeedProfileClient,
        PrinterControl.SKIP_OBJECT: ObjectSkipClient,
    }
)
"""What the client of a printer that declares a control has to implement."""


class ProviderFactory(Protocol):
    provider_id: ProviderId
    capabilities: ProviderCapabilities

    def build(self, config: PrinterConfig) -> PrinterClient: ...
