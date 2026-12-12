"""Compatibility facade and product composition for printer providers.

Wire protocols live in :mod:`printstash_core.printers`.  This module keeps the
historical application imports stable, maps ORM records to immutable configs,
and applies product-level capability gates.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Literal,
    Optional,
    Protocol,
    cast,
    runtime_checkable,
)

from printstash_core.printers import (
    Capability,
    ElegooCentauriConfig,
    HistoryPage,
    MoonrakerConfig,
    MotionAxis,
    OctoPrintConfig,
    PrinterClient,
    PrinterConfig,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    ProviderRegistry,
    PrusaLinkConfig,
    TuningControl,
)
from printstash_core.printers.bambu_feeds import ProjectFeeds
from printstash_core.printers.catalog import PROVIDER_DEFINITIONS
from printstash_core.printers.moonraker_spoolman import SpoolmanObservation

from app.db.models import Printer, PrinterProvider
from app.modules.printing.bambu_adapter import BambuLanProvider
from app.modules.printing.connect import transport
from app.modules.printing.connect.bindings import binding_for
from app.modules.printing.connect.commands import feed_mapping, telemetry
from app.modules.printing.elegoo_centauri import (
    ElegooCentauriClient,
    ElegooCentauriError,
)
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.octoprint import OctoPrintClient, OctoPrintError
from app.modules.printing.prusalink import PrusaLinkClient, PrusaLinkError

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

    async def info(self) -> dict[str, Any]: ...

    async def server_info(self) -> dict[str, Any]: ...

    async def server_config(self) -> dict[str, Any]: ...

    async def printer_config(self) -> dict[str, Any]: ...

    async def query_status(self) -> dict[str, Any]: ...

    async def list_files(self) -> list[dict[str, Any]]: ...

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, Any]: ...

    async def delete_file(self, remote_filename: str) -> dict[str, Any]: ...

    async def start(self, remote_filename: str) -> dict[str, Any]: ...

    async def pause(self) -> dict[str, Any]: ...

    async def resume(self) -> dict[str, Any]: ...

    async def cancel(self) -> dict[str, Any]: ...

    async def run_gcode(self, script: str) -> dict[str, Any]: ...

    async def emergency_stop(self) -> dict[str, Any]: ...

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None: ...


def _require(printer: Printer, *fields: str) -> None:
    if any(not getattr(printer, field, None) for field in fields):
        raise ProviderError(
            "provider_credentials_missing", code="provider_credentials_missing"
        )


class BaseProvider:
    """Capability-gated product adapter with no wire-protocol implementation."""

    provider: PrinterProvider
    capabilities: ProviderCapabilities

    @classmethod
    def build(cls, printer: Printer) -> BaseProvider:  # pragma: no cover - abstract
        raise NotImplementedError

    def _check(self, method: str) -> None:
        capability = _METHOD_CAPABILITY.get(method)
        if capability is not None and not self.capabilities.supports(capability):
            raise ProviderError(
                "operation_not_supported_for_provider",
                code="operation_not_supported_for_provider",
            )

    async def info(self) -> dict[str, Any]:
        raise NotImplementedError

    async def server_info(self) -> dict[str, Any]:
        self._check("server_info")
        return await self.info()

    async def server_config(self) -> dict[str, Any]:
        self._check("server_config")
        raise NotImplementedError

    async def printer_config(self) -> dict[str, Any]:
        self._check("printer_config")
        raise NotImplementedError

    async def query_status(self) -> dict[str, Any]:
        self._check("query_status")
        raise NotImplementedError

    async def list_files(self) -> list[dict[str, Any]]:
        self._check("list_files")
        raise NotImplementedError

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        self._check("upload")
        raise NotImplementedError

    async def delete_file(self, remote_filename: str) -> dict[str, Any]:
        self._check("delete_file")
        raise NotImplementedError

    async def start(self, remote_filename: str) -> dict[str, Any]:
        self._check("start")
        raise NotImplementedError

    async def pause(self) -> dict[str, Any]:
        self._check("pause")
        raise NotImplementedError

    async def resume(self) -> dict[str, Any]:
        self._check("resume")
        raise NotImplementedError

    async def cancel(self) -> dict[str, Any]:
        self._check("cancel")
        raise NotImplementedError

    async def run_gcode(self, script: str) -> dict[str, Any]:
        self._check("run_gcode")
        raise NotImplementedError

    async def emergency_stop(self) -> dict[str, Any]:
        self._check("emergency_stop")
        raise NotImplementedError

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        raise NotImplementedError


class ConnectProvider(BaseProvider):
    """Only explicit calls with an authorized receipt may issue remote commands."""

    def __init__(self, printer: Printer) -> None:
        self.provider = printer.provider
        self.binding = binding_for(printer)
        if self.binding.epoch != printer.edit_epoch:
            raise transport.failure("connect_binding_changed")
        self.capabilities = self.binding.capabilities(printer)

    async def info(self) -> dict[str, Any]:
        return await self.query_status()

    async def query_status(self) -> dict[str, Any]:
        snapshot = await transport.call(
            self.binding.site, "status", **self.binding.target()
        )
        return {"result": {"status": telemetry(snapshot)}}

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        while stop_event is None or not stop_event.is_set():
            snapshot = await self.query_status()
            await on_status(snapshot["result"]["status"])
            if stop_event is None:
                await asyncio.sleep(4)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=4)
                except TimeoutError:
                    continue

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        raise transport.failure("connect_receipt_required")

    async def start(self, remote_filename: str) -> dict[str, Any]:
        raise transport.failure("connect_explicit_start_required")

    async def publish(
        self,
        path: Path,
        name: str,
        size: int,
        sha256: str,
        before_publish: Callable[[], Awaitable[None]],
    ) -> None:
        self._check("upload")
        manifest = {
            **self.binding.target(),
            "name": name,
            "size": size,
            "sha256": sha256,
        }
        await transport.publish(self.binding.site, manifest, path, before_publish)

    async def start_confirmed(
        self,
        name: str,
        sha256: str,
        operation: str,
        *,
        plate: int | None,
        subtask: str | None,
        feeds: ProjectFeeds | None,
    ) -> None:
        self._check("start")
        await transport.call(
            self.binding.site,
            "start",
            **self.binding.target(),
            name=name,
            sha256=sha256,
            operation=operation,
            plate=plate,
            subtask=subtask,
            feeds=feed_mapping(feeds),
        )


class DelegatingProvider(BaseProvider):
    """Translate a core client's errors while retaining the legacy surface."""

    client_error: type[Exception]
    method_map: dict[str, str] = {}

    def __init__(self, client: Any) -> None:
        self.client = client

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        self._check(method)
        try:
            target = getattr(self.client, self.method_map.get(method, method))
            return await target(*args, **kwargs)
        except self.client_error as exc:
            raise ProviderError(
                str(exc), code=getattr(exc, "code", "provider_transport_error")
            ) from exc

    async def info(self) -> dict[str, Any]:
        return await self._call("info")

    async def server_info(self) -> dict[str, Any]:
        self._check("server_info")
        return await self.info()

    async def server_config(self) -> dict[str, Any]:
        return await self._call("server_config")

    async def printer_config(self) -> dict[str, Any]:
        return await self._call("printer_config")

    async def query_status(self) -> dict[str, Any]:
        return await self._call("query_status")

    async def list_files(self) -> list[dict[str, Any]]:
        return await self._call("list_files")

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        return await self._call("upload", local_path, remote_filename)

    async def delete_file(self, remote_filename: str) -> dict[str, Any]:
        return await self._call("delete_file", remote_filename)

    async def start(self, remote_filename: str) -> dict[str, Any]:
        return await self._call("start", remote_filename)

    async def pause(self) -> dict[str, Any]:
        return await self._call("pause")

    async def resume(self) -> dict[str, Any]:
        return await self._call("resume")

    async def cancel(self) -> dict[str, Any]:
        return await self._call("cancel")

    async def run_gcode(self, script: str) -> dict[str, Any]:
        return await self._call("run_gcode", script)

    async def emergency_stop(self) -> dict[str, Any]:
        return await self._call("emergency_stop")

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        await self._call("subscribe_status", on_status, stop_event=stop_event)

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        return await self._call("print_history", since=since, limit=limit)


PROVIDERS: dict[PrinterProvider, type[Any]] = {}


def register(cls: type[Any]) -> type[Any]:
    PROVIDERS[cls.provider] = cls
    return cls


@register
class MoonrakerProvider(DelegatingProvider):
    provider = PrinterProvider.MOONRAKER
    capabilities = PROVIDER_DEFINITIONS[ProviderId.MOONRAKER].capabilities
    client_error = MoonrakerError
    method_map = {
        "printer_config": "query_configfile",
        "list_files": "list_gcode_files",
        "upload": "upload_gcode",
        "start": "start_print",
        "pause": "pause_print",
        "resume": "resume_print",
        "cancel": "cancel_print",
        "delete_file": "delete_gcode_file",
    }

    def __init__(self, base_url: str, api_key: str | None = None) -> None:
        super().__init__(MoonrakerClient(base_url, api_key))

    async def server_info(self) -> dict[str, Any]:
        return await self._call("server_info")

    async def inspect_spoolman(self) -> SpoolmanObservation:
        return cast(SpoolmanObservation, await self._call("inspect_spoolman"))

    async def aclose(self) -> None:
        await self._call("aclose")

    @staticmethod
    def config_from_model(printer: Printer) -> MoonrakerConfig:
        return MoonrakerConfig(
            base_url=printer.moonraker_url or "",
            api_key=printer.api_key,
            variant=printer.provider_variant,
        )

    @classmethod
    def from_config(cls, config: MoonrakerConfig) -> MoonrakerProvider:
        return cls(config.base_url, config.api_key)

    @classmethod
    def build(cls, printer: Printer) -> MoonrakerProvider:
        _require(printer, "moonraker_url")
        return cls.from_config(cls.config_from_model(printer))

    async def list_files(self) -> list[dict[str, Any]]:
        body = await self._call("list_files")
        result = body.get("result", [])
        return result if isinstance(result, list) else []

    async def console_history(self) -> dict[str, Any]:
        return await self._call("console_history")

    async def printer_objects(self) -> dict[str, Any]:
        return await self._call("printer_objects")

    async def temperature_store(self) -> dict[str, Any]:
        return await self._call("temperature_store")

    async def bed_mesh_status(self) -> dict[str, Any]:
        return await self._call("bed_mesh_status")

    async def bed_measurement_supported(self) -> bool:
        return await self._call("bed_measurement_supported")

    async def measure_bed(self) -> dict[str, Any]:
        return await self._machine_command("measure_bed")

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        return await self._call(
            "upload", local_path, remote_filename, start_print=False
        )

    async def home(self, axes: tuple[MotionAxis, ...]) -> dict[str, Any]:
        return await self._machine_command("home", axes)

    async def jog(self, axis: MotionAxis, distance: float) -> dict[str, Any]:
        return await self._machine_command("jog", axis, distance)

    async def extrude(self, distance: float) -> dict[str, Any]:
        return await self._machine_command("extrude", distance)

    async def tune(self, control: TuningControl, percent: float) -> dict[str, Any]:
        return await self._machine_command("tune", control, percent)

    async def _machine_command(
        self,
        method: Literal["home", "jog", "extrude", "tune", "measure_bed"],
        *args: Any,
    ) -> dict[str, Any]:
        self._check("run_gcode")
        return await self._call(method, *args)


register(BambuLanProvider)


@register
class PrusaLinkProvider(DelegatingProvider):
    provider = PrinterProvider.PRUSALINK
    capabilities = PROVIDER_DEFINITIONS[ProviderId.PRUSALINK].capabilities
    client_error = PrusaLinkError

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
class OctoPrintProvider(DelegatingProvider):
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
class ElegooCentauriProvider(DelegatingProvider):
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


def capabilities_for_provider(provider: PrinterProvider) -> ProviderCapabilities:
    return PROVIDERS[provider].capabilities


def capabilities_for_printer(printer: Printer) -> ProviderCapabilities:
    if printer.connect_binding is not None:
        return binding_for(printer).capabilities(printer)
    return capabilities_for_provider(printer.provider)


def printer_config_from_model(printer: Printer) -> PrinterConfig:
    """Copy one ORM record into an immutable, persistence-neutral config."""

    if printer.connect_binding is not None:
        raise transport.failure("connect_remote_only")
    adapter = PROVIDERS.get(printer.provider)
    if adapter is None:
        raise ProviderError("unknown_provider", code="unknown_provider")
    return cast(PrinterConfig, adapter.config_from_model(printer))


class _ProductProviderFactory:
    """Build compatibility adapters from neutral core configurations."""

    def __init__(self, provider_id: ProviderId, adapter_type: type[Any]) -> None:
        self.provider_id = provider_id
        self._adapter_type = adapter_type
        self.capabilities = cast(ProviderCapabilities, adapter_type.capabilities)

    def build(self, config: PrinterConfig) -> PrinterClient:
        return cast(PrinterClient, self._adapter_type.from_config(config))


def build_provider_registry() -> ProviderRegistry:
    """Create the product-owned registry used by the composition root."""

    return ProviderRegistry(
        _ProductProviderFactory(ProviderId(provider.value), adapter_type)
        for provider, adapter_type in PROVIDERS.items()
    )


_BAMBU_SERIAL_MODEL_PREFIXES: dict[str, str] = {
    "00M": "Bambu Lab P1P",
    "01S": "Bambu Lab X1",
    "01P": "Bambu Lab X1 Carbon",
    "030": "Bambu Lab A1 mini",
    "039": "Bambu Lab A1",
}

_PROVIDER_VARIANT_MODEL_NAMES: dict[str, str] = {
    "elegoo_neptune4": "Elegoo Neptune 4 family",
    "elegoo_centauri_carbon": "Elegoo Centauri Carbon",
    "elegoo_centauri_carbon_2": "Elegoo Centauri Carbon 2",
}


def detect_printer_model(printer: Printer) -> Optional[str]:
    if printer.provider_variant in _PROVIDER_VARIANT_MODEL_NAMES:
        return _PROVIDER_VARIANT_MODEL_NAMES[printer.provider_variant]
    if printer.provider == PrinterProvider.BAMBU_LAN and printer.bambu_serial:
        return _BAMBU_SERIAL_MODEL_PREFIXES.get(printer.bambu_serial[:3].upper())
    return None


def provider_diagnostic_summary(
    provider: PrinterProvider, *, capabilities: ProviderCapabilities | None = None
) -> dict[str, object]:
    capabilities = capabilities or capabilities_for_provider(provider)
    return {
        "provider": provider.value,
        "support_level": capabilities.support_level,
        "capabilities": capabilities.action_flags(),
        "unsupported_actions": list(capabilities.unsupported_actions),
        "notes": list(capabilities.support_notes),
    }


def get_provider_client(
    printer: Printer, *, registry: ProviderRegistry
) -> PrinterProviderClient:
    """Build a provider through the registry owned by the composition root.

    Callers must receive the registry from their runtime boundary rather than
    relying on a module-level default.  This keeps provider construction
    isolated per application instance and makes alternate compositions
    straightforward in tests and embedded deployments.
    """
    if printer.connect_binding is not None:
        return ConnectProvider(printer)
    config = printer_config_from_model(printer)
    client = registry.build(config.provider_id, config)
    return cast(PrinterProviderClient, client)
