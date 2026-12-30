"""Compatibility facade and product composition for printer providers.

Wire protocols live in :mod:`printstash_core.printers`.  This module keeps the
historical application imports stable, maps ORM records to immutable configs,
and applies product-level capability gates.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Optional,
    Protocol,
    runtime_checkable,
)

from printstash_core.printers import (
    Capability,
    CrealityLanConfig,
    DuetConfig,
    ElegooCentauriConfig,
    FlashForgeConfig,
    HistoryPage,
    LastRun,
    MoonrakerConfig,
    MotionAxis,
    OctoPrintConfig,
    PrinterClient,
    PrinterConfig,
    PrinterSnapshot,
    PrintObjects,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    ProviderRegistry,
    PrusaLinkConfig,
    Raise3DConfig,
    SnapshotCallback,
    TuningControl,
    UltiMakerConfig,
)
from printstash_core.printers.bambu_families import family_of
from printstash_core.printers.catalog import PROVIDER_DEFINITIONS, SETUP_OPTIONS
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.dialing import use_local_names
from printstash_core.printers.duet import DuetClient
from printstash_core.printers.elegoo_sharing import SharedConnections
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.moonraker_spoolman import SpoolmanObservation
from printstash_core.printers.native_queue import NativeQueue
from printstash_core.printers.raise3d import Raise3DClient
from printstash_core.printers.ultimaker import UltiMakerClient
from pydantic import JsonValue

from app.db.models import Printer, PrinterProvider
from app.modules.printing import local_names
from app.modules.printing.bambu_adapter import BambuLanProvider
from app.modules.printing.elegoo_centauri import (
    ElegooCentauriClient,
    ElegooCentauriError,
)
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.native_dispatch import (
    GrantSource,
    authorization,
    effective_capabilities,
    require_standing_grant,
)
from app.modules.printing.octoprint import OctoPrintClient, OctoPrintError
from app.modules.printing.prusalink import PrusaLinkClient, PrusaLinkError

use_local_names(local_names.find)

# Provider method -> capability required before an adapter may perform I/O.
_METHOD_CAPABILITY: dict[str, Capability] = {
    "query_status": Capability.LIVE_STATUS,
    "list_files": Capability.LIST_FILES,
    "upload": Capability.UPLOAD,
    "delete_file": Capability.DELETE_FILE,
    "start": Capability.START,
    "pause": Capability.PAUSE,
    "resume": Capability.RESUME,
    "cancel": Capability.CANCEL,
    "run_gcode": Capability.SEND_GCODE,
    "emergency_stop": Capability.EMERGENCY_STOP,
    "server_info": Capability.SERVER_INFO,
    "server_config": Capability.SERVER_CONFIG,
    "printer_config": Capability.PRINTER_CONFIG,
    "print_history": Capability.PRINT_HISTORY,
}


@runtime_checkable
class PrinterProviderClient(Protocol):
    """Legacy Moonraker-shaped surface retained for application consumers."""

    capabilities: ProviderCapabilities

    async def info(self) -> dict[str, JsonValue]: ...

    async def server_info(self) -> dict[str, JsonValue]: ...

    async def server_config(self) -> dict[str, JsonValue]: ...

    async def printer_config(self) -> dict[str, JsonValue]: ...

    async def query_status(self) -> dict[str, JsonValue]: ...

    async def list_files(self) -> list[Mapping[str, Any]]: ...

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, JsonValue]: ...

    async def delete_file(self, remote_filename: str) -> dict[str, JsonValue]: ...

    async def start(self, remote_filename: str) -> dict[str, JsonValue]: ...

    async def pause(self) -> dict[str, JsonValue]: ...

    async def resume(self) -> dict[str, JsonValue]: ...

    async def cancel(self) -> dict[str, JsonValue]: ...

    async def run_gcode(self, script: str) -> dict[str, JsonValue]: ...

    async def emergency_stop(self) -> dict[str, JsonValue]: ...

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, JsonValue]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None: ...


@runtime_checkable
class LastRunClient(Protocol):
    """A provider that can name the newest run its printer knows of."""

    async def last_run(self) -> LastRun: ...


@runtime_checkable
class StatusClient(Protocol):
    """A provider that answers a status request."""

    async def query_status(self) -> dict[str, JsonValue]: ...


def status_from_reply(payload: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
    # The core decoder also accepts unwrapped subscription data. Keep that
    # fallback out of request/reply checks, even if a top-level state is ready.
    match payload:
        case {"result": {"status": dict() as status}} if "error" not in payload:
            return status
        case _:
            return None


async def query_dispatch_snapshot(
    provider: StatusClient,
) -> PrinterSnapshot | None:
    """Assess readiness from a status reply, never a bare push update."""
    payload = await provider.query_status()
    if status_from_reply(payload) is None:
        return None
    return PrinterSnapshot.from_legacy_payload(payload)


def _require(printer: Printer, *fields: str) -> None:
    if any(not getattr(printer, field, None) for field in fields):
        raise ProviderError(
            "provider_credentials_missing", code="provider_credentials_missing"
        )


class BaseProvider:
    """Capability-gated product adapter with no wire-protocol implementation."""

    capabilities: ProviderCapabilities

    @classmethod
    def build(cls, printer: Printer) -> BaseProvider:  # pragma: no cover - abstract
        raise NotImplementedError

    def _check(self, method: str) -> None:
        if not self.capabilities.supports(_METHOD_CAPABILITY[method]):
            raise ProviderError(
                "operation_not_supported_for_provider",
                code="operation_not_supported_for_provider",
            )

    async def info(self) -> dict[str, JsonValue]:
        raise NotImplementedError

    async def server_info(self) -> dict[str, JsonValue]:
        self._check("server_info")
        return await self.info()

    async def server_config(self) -> dict[str, JsonValue]:
        self._check("server_config")
        raise NotImplementedError

    async def printer_config(self) -> dict[str, JsonValue]:
        self._check("printer_config")
        raise NotImplementedError

    async def query_status(self) -> dict[str, JsonValue]:
        self._check("query_status")
        raise NotImplementedError

    async def list_files(self) -> list[Mapping[str, Any]]:
        self._check("list_files")
        raise NotImplementedError

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, JsonValue]:
        self._check("upload")
        raise NotImplementedError

    async def delete_file(self, remote_filename: str) -> dict[str, JsonValue]:
        self._check("delete_file")
        raise NotImplementedError

    async def start(self, remote_filename: str) -> dict[str, JsonValue]:
        self._check("start")
        raise NotImplementedError

    async def pause(self) -> dict[str, JsonValue]:
        self._check("pause")
        raise NotImplementedError

    async def resume(self) -> dict[str, JsonValue]:
        self._check("resume")
        raise NotImplementedError

    async def cancel(self) -> dict[str, JsonValue]:
        self._check("cancel")
        raise NotImplementedError

    async def run_gcode(self, script: str) -> dict[str, JsonValue]:
        self._check("run_gcode")
        raise NotImplementedError

    async def emergency_stop(self) -> dict[str, JsonValue]:
        self._check("emergency_stop")
        raise NotImplementedError

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, JsonValue]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        raise NotImplementedError

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        self._check("print_history")
        raise NotImplementedError


type _HistoryClient = (
    MoonrakerClient
    | OctoPrintClient
    | ElegooCentauriClient
    | UltiMakerClient
    | CrealityLanClient
)


type _MonitorClient = DuetClient | FlashForgeClient | Raise3DClient


class DelegatingProvider[Client: _HistoryClient | PrusaLinkClient | _MonitorClient](
    BaseProvider
):
    """Check capabilities before touching the transport and translate its errors."""

    client_error: type[Exception]

    def __init__(self, client: Client) -> None:
        self.client = client
        self.native_queue: NativeQueue | None = None
        self.confirm_grant: Callable[[], None] | None = None

    @contextmanager
    def _operation(self, method: str | None = None) -> Generator[None]:
        if method is not None:
            self._check(method)
        try:
            yield
        except self.client_error as exc:
            raise ProviderError(
                str(exc),
                code=getattr(exc, "code", "provider_transport_error"),
                action_code=getattr(exc, "action_code", None),
                retryable=getattr(exc, "retryable", False),
            ) from exc

    async def query_snapshot(self) -> PrinterSnapshot:
        with self._operation("query_status"):
            return await self.client.query_snapshot()

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        with self._operation("query_status"):
            await self.client.subscribe_snapshots(on_snapshot, stop_event=stop_event)

    async def info(self) -> dict[str, JsonValue]:
        with self._operation():
            return await self.client.info()

    async def server_info(self) -> dict[str, JsonValue]:
        self._check("server_info")
        return await self.info()

    async def server_config(self) -> dict[str, JsonValue]:
        with self._operation("server_config"):
            return await self.client.server_config()

    async def printer_config(self) -> dict[str, JsonValue]:
        with self._operation("printer_config"):
            return await self.client.printer_config()

    async def query_status(self) -> dict[str, JsonValue]:
        with self._operation("query_status"):
            return await self.client.query_status()

    async def list_files(self) -> list[Mapping[str, Any]]:
        with self._operation("list_files"):
            return await self.client.list_files()

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, JsonValue]:
        with self._operation("upload"):
            if self.native_queue is not None:
                await self.native_queue.upload(local_path, remote_filename)
                return {"result": "ok"}
            return await self.client.upload(local_path, remote_filename)

    async def delete_file(self, remote_filename: str) -> dict[str, JsonValue]:
        with self._operation("delete_file"):
            return await self.client.delete_file(remote_filename)

    async def start(self, remote_filename: str) -> dict[str, JsonValue]:
        with self._operation("start"):
            if self.native_queue is not None:
                if self.confirm_grant is not None:
                    await asyncio.to_thread(self.confirm_grant)
                await self.native_queue.start(remote_filename)
                return {"result": "ok"}
            return await self.client.start(remote_filename)

    async def pause(self) -> dict[str, JsonValue]:
        with self._operation("pause"):
            if self.native_queue is not None:
                await self.native_queue.pause()
                return {"result": "ok"}
            return await self.client.pause()

    async def resume(self) -> dict[str, JsonValue]:
        with self._operation("resume"):
            if self.native_queue is not None:
                await self.native_queue.resume()
                return {"result": "ok"}
            return await self.client.resume()

    async def cancel(self) -> dict[str, JsonValue]:
        with self._operation("cancel"):
            if self.native_queue is not None:
                await self.native_queue.cancel()
                return {"result": "ok"}
            return await self.client.cancel()

    async def run_gcode(self, script: str) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.run_gcode(script)

    async def emergency_stop(self) -> dict[str, JsonValue]:
        with self._operation("emergency_stop"):
            return await self.client.emergency_stop()

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, JsonValue]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        with self._operation("query_status"):
            await self.client.subscribe_status(on_status, stop_event=stop_event)


class _HistoryProvider[Client: _HistoryClient](DelegatingProvider[Client]):
    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        with self._operation("print_history"):
            return await self.client.print_history(since=since, limit=limit)


class DeclaresProvider(Protocol):
    """A class filed under the provider it names.

    ``BaseProvider`` does not annotate ``provider``: an inherited annotation would
    let a subclass that never assigns one satisfy this protocol.
    """

    provider: PrinterProvider
    capabilities: ProviderCapabilities

    @staticmethod
    def config_from_model(printer: Printer) -> PrinterConfig: ...

    @classmethod
    def from_config(cls, config: Any) -> PrinterClient: ...


PROVIDERS: dict[PrinterProvider, type[DeclaresProvider]] = {}


def register[AdapterT: DeclaresProvider](cls: type[AdapterT]) -> type[AdapterT]:
    PROVIDERS[cls.provider] = cls
    return cls


@register
class MoonrakerProvider(_HistoryProvider[MoonrakerClient]):
    provider = PrinterProvider.MOONRAKER
    capabilities = PROVIDER_DEFINITIONS[ProviderId.MOONRAKER].capabilities
    client_error = MoonrakerError

    def __init__(
        self, base_url: str, api_key: str | None = None, *, variant: str | None = None
    ) -> None:
        super().__init__(MoonrakerClient(base_url, api_key, variant=variant))

    async def server_info(self) -> dict[str, JsonValue]:
        with self._operation("server_info"):
            return await self.client.server_info()

    async def inspect_spoolman(self) -> SpoolmanObservation:
        with self._operation():
            return await self.client.inspect_spoolman()

    async def aclose(self) -> None:
        with self._operation():
            await self.client.aclose()

    @staticmethod
    def config_from_model(printer: Printer) -> MoonrakerConfig:
        return MoonrakerConfig(
            base_url=printer.moonraker_url or "",
            api_key=printer.api_key,
            variant=printer.provider_variant,
        )

    @classmethod
    def from_config(cls, config: MoonrakerConfig) -> MoonrakerProvider:
        return cls(config.base_url, config.api_key, variant=config.variant)

    @classmethod
    def build(cls, printer: Printer) -> MoonrakerProvider:
        _require(printer, "moonraker_url")
        return cls.from_config(cls.config_from_model(printer))

    async def last_run(self) -> LastRun:
        with self._operation():
            return await self.client.last_run()

    async def console_history(self) -> dict[str, JsonValue]:
        with self._operation():
            return await self.client.console_history()

    async def printer_objects(self) -> dict[str, JsonValue]:
        with self._operation():
            return await self.client.printer_objects()

    async def temperature_store(self) -> dict[str, JsonValue]:
        with self._operation():
            return await self.client.temperature_store()

    async def bed_mesh_status(self) -> dict[str, JsonValue]:
        with self._operation():
            return await self.client.bed_mesh_status()

    async def bed_measurement_supported(self) -> bool:
        with self._operation():
            return await self.client.bed_measurement_supported()

    async def measure_bed(self) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.measure_bed()

    async def print_objects(self) -> PrintObjects:
        with self._operation("query_status"):
            return await self.client.print_objects()

    async def skip_object(
        self, name: str, filename: str, started_at: datetime | None
    ) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.skip_object(name, filename, started_at)

    async def home(self, axes: tuple[MotionAxis, ...]) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.home(axes)

    async def jog(self, axis: MotionAxis, distance: float) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.jog(axis, distance)

    async def extrude(self, distance: float) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.extrude(distance)

    async def tune(
        self, control: TuningControl, percent: float
    ) -> dict[str, JsonValue]:
        with self._operation("run_gcode"):
            return await self.client.tune(control, percent)


register(BambuLanProvider)


@register
class PrusaLinkProvider(DelegatingProvider[PrusaLinkClient]):
    provider = PrinterProvider.PRUSALINK
    capabilities = PROVIDER_DEFINITIONS[ProviderId.PRUSALINK].capabilities
    client_error = PrusaLinkError

    async def upload_with_storage(self, local_path: Path, remote_filename: str) -> str:
        with self._operation("upload"):
            storage, _ = await self.client.upload_to_storage(
                local_path, remote_filename
            )
            return storage

    @staticmethod
    def _target(path: str) -> tuple[str | None, str]:
        if not path.startswith("/"):
            return None, path
        storage, _, name = path[1:].partition("/")
        if not storage or not name:
            raise ProviderError("remote_filename_invalid", code="provider_error")
        return storage, name

    async def delete_file(
        self, remote_filename: str, *, before_delete: Callable[[], None] | None = None
    ) -> dict[str, JsonValue]:
        storage, name = self._target(remote_filename)
        with self._operation("delete_file"):
            return await self.client.delete_file(
                name, expected_storage=storage, before_delete=before_delete
            )

    async def start(
        self,
        remote_filename: str,
        *,
        before_publish: Callable[[], Awaitable[None]] | None = None,
    ) -> dict[str, JsonValue]:
        storage, name = self._target(remote_filename)
        with self._operation("start"):
            return await self.client.start(
                name, before_publish=before_publish, expected_storage=storage
            )

    @staticmethod
    def config_from_model(printer: Printer) -> PrusaLinkConfig:
        return PrusaLinkConfig(
            base_url=printer.prusalink_url or "",
            auth_mode=printer.prusalink_auth_mode or "",
            username=printer.prusalink_username,
            password=printer.prusalink_password,
            api_key=printer.prusalink_api_key,
        )

    @classmethod
    def from_config(cls, config: PrusaLinkConfig) -> PrusaLinkProvider:
        return cls(
            PrusaLinkClient(
                config.base_url,
                auth_mode=config.auth_mode,
                username=config.username,
                password=config.password,
                api_key=config.api_key,
            )
        )

    @classmethod
    def build(cls, printer: Printer) -> PrusaLinkProvider:
        _require(printer, "prusalink_url", "prusalink_auth_mode")
        if printer.prusalink_auth_mode == "digest":
            _require(printer, "prusalink_username", "prusalink_password")
        if printer.prusalink_auth_mode == "api_key":
            _require(printer, "prusalink_api_key")
        return cls.from_config(cls.config_from_model(printer))


@register
class OctoPrintProvider(_HistoryProvider[OctoPrintClient]):
    provider = PrinterProvider.OCTOPRINT
    capabilities = PROVIDER_DEFINITIONS[ProviderId.OCTOPRINT].capabilities
    client_error = OctoPrintError

    @staticmethod
    def config_from_model(printer: Printer) -> OctoPrintConfig:
        return OctoPrintConfig(
            base_url=printer.octoprint_url or "",
            api_key=printer.octoprint_api_key or "",
        )

    @classmethod
    def from_config(cls, config: OctoPrintConfig) -> OctoPrintProvider:
        return cls(OctoPrintClient(config.base_url, api_key=config.api_key))

    @classmethod
    def build(cls, printer: Printer) -> OctoPrintProvider:
        _require(printer, "octoprint_url", "octoprint_api_key")
        return cls.from_config(cls.config_from_model(printer))


@register
class ElegooCentauriProvider(_HistoryProvider[ElegooCentauriClient]):
    provider = PrinterProvider.ELEGOO_CENTAURI
    capabilities = PROVIDER_DEFINITIONS[ProviderId.ELEGOO_CENTAURI].capabilities
    client_error = ElegooCentauriError
    _VARIANTS = {"elegoo_centauri_carbon", "elegoo_centauri_carbon_2"}

    @staticmethod
    def config_from_model(printer: Printer) -> ElegooCentauriConfig:
        return ElegooCentauriConfig(
            host=printer.elegoo_centauri_host or "",
            model=printer.provider_variant or "",
            access_code=printer.elegoo_centauri_access_code,
            mainboard_id=printer.elegoo_centauri_mainboard_id,
        )

    @classmethod
    def from_config(cls, config: ElegooCentauriConfig) -> ElegooCentauriProvider:
        return cls(
            ElegooCentauriClient(
                config.host,
                model=config.model,
                access_code=config.access_code,
                mainboard_id=config.mainboard_id,
            )
        )

    @classmethod
    def build(cls, printer: Printer) -> ElegooCentauriProvider:
        _require(printer, "elegoo_centauri_host")
        if printer.provider_variant not in cls._VARIANTS:
            raise ProviderError(
                "provider_credentials_missing", code="provider_credentials_missing"
            )
        if printer.provider_variant == "elegoo_centauri_carbon_2":
            _require(printer, "elegoo_centauri_access_code")
        return cls.from_config(cls.config_from_model(printer))


@register
class CrealityLanProvider(_HistoryProvider[CrealityLanClient]):
    provider = PrinterProvider.CREALITY_LAN
    capabilities = PROVIDER_DEFINITIONS[ProviderId.CREALITY_LAN].capabilities
    client_error = ProviderError

    @staticmethod
    def config_from_model(printer: Printer) -> CrealityLanConfig:
        return CrealityLanConfig(printer.creality_url or "")

    @classmethod
    def from_config(cls, config: CrealityLanConfig) -> CrealityLanProvider:
        return cls(CrealityLanClient.from_config(config))

    @classmethod
    def build(cls, printer: Printer) -> CrealityLanProvider:
        return cls.from_config(cls.config_from_model(printer))


@register
class DuetProvider(DelegatingProvider[DuetClient]):
    provider = PrinterProvider.DUET
    capabilities = PROVIDER_DEFINITIONS[ProviderId.DUET].capabilities
    client_error = ProviderError

    @staticmethod
    def config_from_model(printer: Printer) -> DuetConfig:
        return DuetConfig(printer.duet_url or "", printer.duet_password)

    @classmethod
    def from_config(cls, config: DuetConfig) -> DuetProvider:
        return cls(DuetClient.from_config(config))

    @classmethod
    def build(cls, printer: Printer) -> DuetProvider:
        return cls.from_config(cls.config_from_model(printer))


@register
class FlashForgeProvider(DelegatingProvider[FlashForgeClient]):
    provider = PrinterProvider.FLASHFORGE
    capabilities = PROVIDER_DEFINITIONS[ProviderId.FLASHFORGE].capabilities
    client_error = ProviderError

    @staticmethod
    def config_from_model(printer: Printer) -> FlashForgeConfig:
        return FlashForgeConfig(
            base_url=printer.flashforge_url or "",
            serial=printer.flashforge_serial or "",
            check_code=printer.flashforge_check_code or "",
        )

    @classmethod
    def from_config(cls, config: FlashForgeConfig) -> FlashForgeProvider:
        return cls(FlashForgeClient.from_config(config))

    @classmethod
    def build(cls, printer: Printer) -> FlashForgeProvider:
        return cls.from_config(cls.config_from_model(printer))


@register
class UltiMakerProvider(_HistoryProvider[UltiMakerClient]):
    provider = PrinterProvider.ULTIMAKER
    capabilities = PROVIDER_DEFINITIONS[ProviderId.ULTIMAKER].capabilities
    client_error = ProviderError

    @staticmethod
    def config_from_model(printer: Printer) -> UltiMakerConfig:
        return UltiMakerConfig(printer.ultimaker_url or "")

    @classmethod
    def from_config(cls, config: UltiMakerConfig) -> UltiMakerProvider:
        return cls(UltiMakerClient.from_config(config))

    @classmethod
    def build(cls, printer: Printer) -> UltiMakerProvider:
        return cls.from_config(cls.config_from_model(printer))


@register
class Raise3DProvider(DelegatingProvider[Raise3DClient]):
    provider = PrinterProvider.RAISE3D
    capabilities = PROVIDER_DEFINITIONS[ProviderId.RAISE3D].capabilities
    client_error = ProviderError

    @staticmethod
    def config_from_model(printer: Printer) -> Raise3DConfig:
        return Raise3DConfig(printer.raise3d_url or "", printer.raise3d_password or "")

    @classmethod
    def from_config(cls, config: Raise3DConfig) -> Raise3DProvider:
        return cls(Raise3DClient.from_config(config))

    @classmethod
    def build(cls, printer: Printer) -> Raise3DProvider:
        return cls.from_config(cls.config_from_model(printer))

    async def last_run(self) -> LastRun:
        with self._operation("query_status"):
            return await self.client.last_run()


def _adapter_capabilities(adapter: type[DeclaresProvider]) -> ProviderCapabilities:
    capabilities = getattr(adapter, "capabilities", None)
    if not isinstance(capabilities, ProviderCapabilities):
        raise ProviderError("invalid_provider_factory", code="invalid_provider_factory")
    return capabilities


CapabilityLookup = Callable[[PrinterProvider], ProviderCapabilities]


def capabilities_for_provider(provider: PrinterProvider) -> ProviderCapabilities:
    return _adapter_capabilities(PROVIDERS[provider])


def can_schedule_printer(caps: ProviderCapabilities | None) -> bool:
    return caps is not None and caps.can_upload and caps.can_start


def routing_capabilities(
    lookup: CapabilityLookup, provider: PrinterProvider
) -> ProviderCapabilities | None:
    """A saved printer may outlive its integration in this installation."""
    try:
        return lookup(provider)
    except ProviderError as error:
        if error.code == "unknown_provider":
            return None
        raise


def printer_config_from_model(
    printer: Printer,
    *,
    adapters: Mapping[PrinterProvider, type[DeclaresProvider]] | None = None,
) -> PrinterConfig:
    """Copy one ORM record into an immutable, persistence-neutral config."""

    adapter = (PROVIDERS if adapters is None else adapters).get(printer.provider)
    if adapter is None:
        raise ProviderError("unknown_provider", code="unknown_provider")
    return adapter.config_from_model(printer)


class _ProductProviderFactory:
    """Build compatibility adapters from neutral core configurations."""

    def __init__(
        self, provider_id: ProviderId, adapter_type: type[DeclaresProvider]
    ) -> None:
        self.provider_id = provider_id
        self._adapter_type = adapter_type
        self.capabilities = _adapter_capabilities(adapter_type)

    def build(self, config: PrinterConfig) -> PrinterClient:
        client = self._adapter_type.from_config(config)
        if not isinstance(client, PrinterClient):
            raise ProviderError(
                "invalid_provider_factory", code="invalid_provider_factory"
            )
        return client


class PrinterProviderRegistry(ProviderRegistry):
    """Keep ORM conversion and client construction on the same adapter snapshot."""

    def __init__(
        self, adapters: Mapping[PrinterProvider, type[DeclaresProvider]]
    ) -> None:
        self._adapters = dict(adapters)
        self._elegoo_connections = SharedConnections()
        super().__init__(
            _ProductProviderFactory(ProviderId(provider.value), adapter)
            for provider, adapter in self._adapters.items()
        )

    def __call__(self, printer: Printer) -> PrinterProviderClient:
        return get_provider_client(printer, registry=self)

    def config_for_printer(self, printer: Printer) -> PrinterConfig:
        return printer_config_from_model(printer, adapters=self._adapters)

    def build_for_printer(self, printer: Printer) -> PrinterClient:
        config = self.config_for_printer(printer)
        client = self.build(printer.provider.value, config)
        if isinstance(client, ElegooCentauriProvider) and printer.id is not None:
            client.client.share(self._elegoo_connections.of(printer.id, config))
        permission = authorization(printer)
        if (
            permission is not None
            and isinstance(client, DelegatingProvider)
            and isinstance(
                config,
                (
                    Raise3DConfig,
                    UltiMakerConfig,
                    DuetConfig,
                    FlashForgeConfig,
                    CrealityLanConfig,
                ),
            )
        ):
            client.native_queue = NativeQueue(config, permission.pairing)
            if permission.source is GrantSource.PRINTER:
                assert printer.id is not None and printer.dispatch_grant is not None
                client.confirm_grant = partial(
                    require_standing_grant, printer.id, printer.dispatch_grant
                )
            client.capabilities = effective_capabilities(printer, client.capabilities)
        return client


def build_provider_registry() -> PrinterProviderRegistry:
    """Create the product-owned registry used by the composition root."""

    return PrinterProviderRegistry(PROVIDERS)


_PROVIDER_VARIANT_MODEL_NAMES = {
    option.variant: option.label for option in SETUP_OPTIONS if option.variant
}


def detect_printer_model(printer: Printer) -> Optional[str]:
    if printer.provider_variant in _PROVIDER_VARIANT_MODEL_NAMES:
        return _PROVIDER_VARIANT_MODEL_NAMES[printer.provider_variant]
    if printer.provider == PrinterProvider.BAMBU_LAN and printer.bambu_serial:
        family = family_of(printer.bambu_serial)
        return None if family is None else family.name
    return None


def provider_diagnostic_summary(
    provider: PrinterProvider,
    *,
    registry: ProviderRegistry | None = None,
    printer: Printer | None = None,
) -> dict[str, object]:
    capabilities = (
        capabilities_for_provider(provider)
        if registry is None
        else registry.capabilities(provider.value)
    )
    if printer is not None:
        capabilities = effective_capabilities(printer, capabilities)
    return {
        "provider": provider.value,
        "capabilities": capabilities.action_flags(),
        "unsupported_actions": list(capabilities.unsupported_actions),
        "notes": list(capabilities.support_notes),
    }


def get_provider_client(
    printer: Printer, *, registry: PrinterProviderRegistry
) -> PrinterProviderClient:
    """Build a provider through the registry owned by the composition root.

    Callers must receive the registry from their runtime boundary rather than
    relying on a module-level default.  This keeps provider construction
    isolated per application instance and makes alternate compositions
    straightforward in tests and embedded deployments.
    """
    client = registry.build_for_printer(printer)
    if not isinstance(client, PrinterProviderClient):
        raise ProviderError("invalid_provider_factory", code="invalid_provider_factory")
    return client
