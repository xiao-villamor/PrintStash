"""Immutable, framework-neutral printer models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from math import ceil, isfinite
from types import MappingProxyType
from typing import Any, ClassVar, TypeAlias, cast

CHAMBER_SENSOR = "temperature_sensor chamber"
CHAMBER_HEATER = "heater_generic chamber"


class ProviderId(StrEnum):
    """Stable identifiers for supported printer protocols."""

    MOONRAKER = "moonraker"
    BAMBU_LAN = "bambu_lan"
    PRUSALINK = "prusalink"
    ELEGOO_CENTAURI = "elegoo_centauri"
    OCTOPRINT = "octoprint"
    FLASHFORGE = "flashforge"
    CREALITY_LAN = "creality_lan"
    DUET = "duet"
    ULTIMAKER = "ultimaker"
    RAISE3D = "raise3d"


class Capability(StrEnum):
    """Provider action vocabulary shared by all transports."""

    START = "start"
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    LIVE_STATUS = "live_status"
    UPLOAD = "upload"
    LIST_FILES = "list_files"
    SEND_GCODE = "send_gcode"
    MEASURED_CONSUMPTION = "measured_consumption"
    DELETE_FILE = "delete_file"
    EMERGENCY_STOP = "emergency_stop"
    SERVER_INFO = "server_info"
    SERVER_CONFIG = "server_config"
    PRINTER_CONFIG = "printer_config"
    MATERIAL_STATE = "material_state"
    PRINT_HISTORY = "print_history"


class PrintArtifactFormat(StrEnum):
    """Stored print formats a provider can accept without conversion."""

    GCODE_TEXT = "gcode_text"
    BGCODE_BINARY = "bgcode_binary"


class MotionAxis(StrEnum):
    X = "x"
    Y = "y"
    Z = "z"

    @property
    def coordinate_index(self) -> int:
        return "xyz".index(self.value)


class StartRefusal(StrEnum):
    """Why a print was not started, each one proof that no start was accepted."""

    BUSY = "printer_busy"
    NOT_READY = "printer_not_ready"
    NO_ANSWER = "printer_did_not_answer"


class FileRefusal(StrEnum):
    """Why the printer's own storage stopped a start, each one proof of no start."""

    NOT_VISIBLE = "printer_file_not_visible"
    LIST_TOO_LARGE = "printer_file_list_too_large"


FEED_MAPPING_UNSUPPORTED = "feed_mapping_unsupported"


class PrintCommandFailure(StrEnum):
    """Why a pause, resume or cancel has no result to show."""

    IN_PROGRESS = "printer_command_in_progress"
    UNCONFIRMED = "printer_command_unconfirmed"


class TuningControl(StrEnum):
    FAN = "fan"
    SPEED = "speed"
    FLOW = "flow"


class PrinterControl(StrEnum):
    """What a person can change on a machine besides its prints and its motion."""

    LIGHT = "light"
    SPEED_PROFILE = "speed_profile"
    SKIP_OBJECT = "skip_object"


class PrinterLight(StrEnum):
    CHAMBER = "chamber"
    CHAMBER_2 = "chamber_2"


class SpeedProfile(StrEnum):
    SILENT = "silent"
    STANDARD = "standard"
    SPORT = "sport"
    LUDICROUS = "ludicrous"


_SAME_START = timedelta(seconds=30)


@dataclass(frozen=True)
class PrintObject:
    """One of the parts that a print announces, by the printer's own name."""

    name: str
    center: tuple[float, float] | None
    skipped: bool
    printing: bool


@dataclass(frozen=True)
class PrintObjects:
    """The parts of the print that is on the printer now.

    ``started_at`` tells one run of a file from the next. It is worked out from the
    time the printer says it has been printing, so two readings of one run differ a
    little.
    """

    filename: str
    objects: tuple[PrintObject, ...]
    started_at: datetime | None = None

    def is_run(self, filename: str, started_at: datetime | None) -> bool:
        """Whether this is that run. A time nobody knows does not tell them apart."""
        if self.filename != filename:
            return False
        if self.started_at is None or started_at is None:
            return True
        return abs(self.started_at - started_at) <= _SAME_START

    def named(self, name: str) -> PrintObject | None:
        return next((entry for entry in self.objects if entry.name == name), None)

    @property
    def left(self) -> int:
        return sum(not entry.skipped for entry in self.objects)


class MachineControlConflict(StrEnum):
    NOT_READY = "printer_not_ready"
    BUSY = "printer_not_idle"
    AXIS_NOT_HOMED = "axis_not_homed"
    OUT_OF_BOUNDS = "move_out_of_bounds"
    COLD_EXTRUDER = "extruder_too_cold"
    UNAVAILABLE = "machine_control_unavailable"
    FAN_UNAVAILABLE = "part_cooling_fan_unavailable"
    BED_AXES_NOT_HOMED = "bed_measurement_axes_not_homed"
    BED_MEASUREMENT_UNSUPPORTED = "bed_measurement_unsupported"
    NOT_PRINTING = "printer_not_printing"
    PRINT_CHANGED = "print_changed"
    OBJECT_NOT_FOUND = "print_object_not_found"
    LAST_OBJECT = "print_object_last"
    OBJECT_NAME_UNSAFE = "print_object_name_unsafe"
    SKIP_UNPROVEN = "print_object_skip_unproven"


class MachineControlError(RuntimeError):
    def __init__(self, reason: MachineControlConflict) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ProviderError(RuntimeError):
    """Exception boundary shared by provider implementations.

    ``code`` remains the coarse compatibility category used by the provider
    facade.  ``action_code`` is the stable, actionable reason callers should
    persist or show to an operator (for example ``bambu_ftps_not_found``).
    Keeping both lets older integrations continue to branch on
    ``provider_error`` while newer API contracts can expose the precise cause.
    Retries are opt-in: transports must explicitly mark an error retryable;
    arbitrary provider failures remain one-shot by default.
    """

    def __init__(
        self,
        detail: str,
        *,
        code: str = "provider_error",
        action_code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        # Never promote an arbitrary remote/detail string into an actionable
        # machine code. Provider implementations opt into a more precise code
        # explicitly (the Bambu FTPS classifier does so).
        self.action_code = action_code or code
        self.retryable = retryable


_UNSUPPORTED_ACTION_ORDER: tuple[Capability, ...] = (
    Capability.UPLOAD,
    Capability.LIST_FILES,
    Capability.DELETE_FILE,
    Capability.SEND_GCODE,
    Capability.EMERGENCY_STOP,
    Capability.MEASURED_CONSUMPTION,
)


@dataclass(frozen=True)
class ProviderCapabilities:
    """Capabilities and support metadata declared by a provider factory."""

    supported: frozenset[Capability]
    accepted_print_formats: frozenset[PrintArtifactFormat] = frozenset()
    controls: frozenset[PrinterControl] = frozenset()
    support_notes: tuple[str, ...] = ()
    requires_ready_before_send: bool = False
    refuses_start_over_print: bool = False
    """Whether the printer itself rejects a start while it has a print.

    False where a start replaces a paused print, and where no source says that
    it does not. PrintStash is then the only guard, so it starts nothing
    without an answer about the current print.
    """

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported", frozenset(self.supported))
        object.__setattr__(self, "controls", frozenset(self.controls))
        object.__setattr__(
            self,
            "accepted_print_formats",
            frozenset(self.accepted_print_formats),
        )
        object.__setattr__(self, "support_notes", tuple(self.support_notes))
        if self.can_upload and not self.accepted_print_formats:
            raise ValueError("upload providers must declare an accepted print format")

    def supports(self, capability: Capability) -> bool:
        return capability in self.supported

    def offers(self, control: PrinterControl) -> bool:
        return control in self.controls

    def accepts_format(self, artifact_format: PrintArtifactFormat) -> bool:
        return artifact_format in self.accepted_print_formats

    @property
    def can_start(self) -> bool:
        return self.supports(Capability.START)

    @property
    def can_pause(self) -> bool:
        return self.supports(Capability.PAUSE)

    @property
    def can_resume(self) -> bool:
        return self.supports(Capability.RESUME)

    @property
    def can_cancel(self) -> bool:
        return self.supports(Capability.CANCEL)

    @property
    def can_live_status(self) -> bool:
        return self.supports(Capability.LIVE_STATUS)

    @property
    def can_upload(self) -> bool:
        return self.supports(Capability.UPLOAD)

    @property
    def can_list_files(self) -> bool:
        return self.supports(Capability.LIST_FILES)

    @property
    def can_send_gcode(self) -> bool:
        return self.supports(Capability.SEND_GCODE)

    @property
    def can_measure_consumption(self) -> bool:
        return self.supports(Capability.MEASURED_CONSUMPTION)

    @property
    def can_report_material_state(self) -> bool:
        return self.supports(Capability.MATERIAL_STATE)

    @property
    def can_import_history(self) -> bool:
        return self.supports(Capability.PRINT_HISTORY)

    @property
    def unsupported_actions(self) -> tuple[str, ...]:
        return tuple(
            capability.value
            for capability in _UNSUPPORTED_ACTION_ORDER
            if not self.supports(capability)
        )

    def action_flags(self) -> dict[str, bool]:
        return {
            "can_start": self.can_start,
            "can_pause": self.can_pause,
            "can_resume": self.can_resume,
            "can_cancel": self.can_cancel,
            "can_live_status": self.can_live_status,
            "can_upload": self.can_upload,
            "can_list_files": self.can_list_files,
            "can_send_gcode": self.can_send_gcode,
            "can_measure_consumption": self.can_measure_consumption,
            "can_report_material_state": self.can_report_material_state,
            "can_import_history": self.can_import_history,
        }

    def as_api_dict(self) -> dict[str, object]:
        return {
            **self.action_flags(),
            "controls": [
                control.value for control in PrinterControl if self.offers(control)
            ],
            "support_notes": list(self.support_notes),
            "unsupported_actions": list(self.unsupported_actions),
            "accepted_print_formats": [
                artifact_format.value
                for artifact_format in PrintArtifactFormat
                if self.accepts_format(artifact_format)
            ],
        }


def _credentials_missing() -> None:
    raise ProviderError(
        "provider_credentials_missing", code="provider_credentials_missing"
    )


def _require_values(*values: str | None) -> None:
    if any(value is None or not value.strip() for value in values):
        _credentials_missing()


@dataclass(frozen=True)
class MoonrakerConfig:
    base_url: str
    api_key: str | None = None
    variant: str | None = None

    provider_id: ClassVar[ProviderId] = ProviderId.MOONRAKER

    def __post_init__(self) -> None:
        _require_values(self.base_url)


@dataclass(frozen=True)
class BambuConfig:
    host: str
    serial: str
    access_code: str

    provider_id: ClassVar[ProviderId] = ProviderId.BAMBU_LAN

    def __post_init__(self) -> None:
        _require_values(self.host, self.serial, self.access_code)


@dataclass(frozen=True)
class PrusaLinkConfig:
    base_url: str
    auth_mode: str
    username: str | None = None
    password: str | None = None
    api_key: str | None = None

    provider_id: ClassVar[ProviderId] = ProviderId.PRUSALINK

    def __post_init__(self) -> None:
        _require_values(self.base_url, self.auth_mode)
        if self.auth_mode == "digest":
            _require_values(self.username, self.password)
        elif self.auth_mode == "api_key":
            _require_values(self.api_key)
        else:
            _credentials_missing()


@dataclass(frozen=True)
class OctoPrintConfig:
    base_url: str
    api_key: str

    provider_id: ClassVar[ProviderId] = ProviderId.OCTOPRINT

    def __post_init__(self) -> None:
        _require_values(self.base_url, self.api_key)


@dataclass(frozen=True)
class UltiMakerConfig:
    base_url: str

    provider_id: ClassVar[ProviderId] = ProviderId.ULTIMAKER

    def __post_init__(self) -> None:
        _require_values(self.base_url)


@dataclass(frozen=True)
class Raise3DConfig:
    base_url: str
    password: str = field(repr=False)

    provider_id: ClassVar[ProviderId] = ProviderId.RAISE3D

    def __post_init__(self) -> None:
        _require_values(self.base_url, self.password)


@dataclass(frozen=True)
class DuetConfig:
    base_url: str
    password: str | None = field(default=None, repr=False)

    provider_id: ClassVar[ProviderId] = ProviderId.DUET

    def __post_init__(self) -> None:
        _require_values(self.base_url)
        if self.password is not None:
            _require_values(self.password)


@dataclass(frozen=True)
class CrealityLanConfig:
    base_url: str

    provider_id: ClassVar[ProviderId] = ProviderId.CREALITY_LAN

    def __post_init__(self) -> None:
        _require_values(self.base_url)


@dataclass(frozen=True)
class FlashForgeConfig:
    base_url: str
    serial: str
    check_code: str = field(repr=False)

    provider_id: ClassVar[ProviderId] = ProviderId.FLASHFORGE

    def __post_init__(self) -> None:
        _require_values(self.base_url, self.serial, self.check_code)


@dataclass(frozen=True)
class ElegooCentauriConfig:
    host: str
    model: str
    access_code: str | None = None
    mainboard_id: str | None = None

    provider_id: ClassVar[ProviderId] = ProviderId.ELEGOO_CENTAURI
    _MODELS: ClassVar[frozenset[str]] = frozenset(
        {"elegoo_centauri_carbon", "elegoo_centauri_carbon_2"}
    )

    def __post_init__(self) -> None:
        _require_values(self.host, self.model)
        if self.model not in self._MODELS:
            _credentials_missing()
        if self.model == "elegoo_centauri_carbon_2":
            _require_values(self.access_code)


PrinterConfig: TypeAlias = (
    MoonrakerConfig
    | BambuConfig
    | PrusaLinkConfig
    | OctoPrintConfig
    | FlashForgeConfig
    | CrealityLanConfig
    | DuetConfig
    | UltiMakerConfig
    | Raise3DConfig
    | ElegooCentauriConfig
)


JsonScalar: TypeAlias = str | int | float | bool | None
FrozenValue: TypeAlias = (
    JsonScalar | tuple["FrozenValue", ...] | Mapping[str, "FrozenValue"]
)


def _freeze(value: Any) -> FrozenValue:
    """Take a recursively immutable defensive copy of JSON-like data."""

    if isinstance(value, Mapping):
        frozen = {str(key): _freeze(item) for key, item in value.items()}
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    # Legacy payloads are JSON-shaped in production. Keeping an unexpected
    # scalar by value would expose mutable provider objects, so retain a stable
    # representation instead.
    return repr(value)


def _freeze_mapping(value: Mapping[str, Any] | None) -> Mapping[str, FrozenValue]:
    if value is None:
        return MappingProxyType({})
    frozen = _freeze(value)
    return cast(Mapping[str, FrozenValue], frozen)


def _thaw(value: FrozenValue) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _extra(
    source: Mapping[str, Any], known: frozenset[str]
) -> Mapping[str, FrozenValue]:
    return _freeze_mapping(
        {key: value for key, value in source.items() if key not in known}
    )


_PRINT_FIELDS = frozenset(
    {
        "state",
        "filename",
        "print_duration",
        "total_duration",
        "remaining_minutes",
        "filament_used",
        "slicer_filament_g",
        "message",
        "external_display_name",
        "external_task_id",
        "external_subtask_id",
        "external_project_id",
        "external_profile_id",
        "external_gcode_file",
        "external_artifact_path",
        "external_plate_index",
        "external_current_layer",
        "external_total_layers",
        "external_nozzle_diameter",
        "run_id",
        "run_started_at",
    }
)
_STORAGE_FIELDS = frozenset({"progress", "file_position", "file_size"})
_TEMPERATURE_FIELDS = frozenset({"temperature", "target", "can_extrude"})
_TOOLHEAD_FIELDS = frozenset(
    {"position", "homed_axes", "axis_minimum", "axis_maximum", "extruder"}
)
_WEBHOOK_FIELDS = frozenset({"state", "state_message"})
_GCODE_MOVE_FIELDS = frozenset(
    {
        "gcode_position",
        "speed_factor",
        "extrude_factor",
        "absolute_coordinates",
        "absolute_extrude",
    }
)


@dataclass(frozen=True)
class TemperatureSnapshot:
    """One temperature sensor reading."""

    temperature: int | float | None = None
    target: int | float | None = None
    extra: Mapping[str, FrozenValue] = field(default_factory=dict)
    can_extrude: bool | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "extra", _freeze_mapping(self.extra))


@dataclass(frozen=True)
class GcodeMoveSnapshot:
    """Klipper parsing state and override factors."""

    position: tuple[int | float, ...] | None = None
    speed_factor: int | float | None = None
    extrude_factor: int | float | None = None
    absolute_coordinates: bool | None = None
    absolute_extrude: bool | None = None

    def __post_init__(self) -> None:
        if self.position is not None:
            object.__setattr__(self, "position", tuple(self.position))


@dataclass(frozen=True)
class PrintSnapshot:
    """Current print lifecycle, progress, and reported source metadata."""

    state: str | None = None
    filename: str | None = None
    progress: int | float | None = None
    print_duration: int | float | None = None
    total_duration: int | float | None = None
    remaining_minutes: int | None = field(default=None, kw_only=True)
    filament_used: int | float | None = None
    slicer_filament_g: float | None = field(default=None, kw_only=True)
    message: str | None = None
    file_position: int | float | None = None
    file_size: int | float | None = None
    external_display_name: str | None = None
    external_task_id: str | None = None
    external_subtask_id: str | None = None
    external_project_id: str | None = None
    external_profile_id: str | None = None
    external_gcode_file: str | None = None
    external_artifact_path: str | None = None
    external_plate_index: int | None = None
    external_current_layer: int | None = None
    external_total_layers: int | None = None
    external_nozzle_diameter: int | float | None = None
    # The provider's identifier for the run this report describes, and the
    # run's start on the printer's clock (epoch seconds), when it reports them.
    run_id: str | None = None
    run_started_at: int | float | None = None
    extra: Mapping[str, FrozenValue] = field(default_factory=dict)
    storage_extra: Mapping[str, FrozenValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "extra", _freeze_mapping(self.extra))
        object.__setattr__(self, "storage_extra", _freeze_mapping(self.storage_extra))


@dataclass(frozen=True)
class MaterialSlotSnapshot:
    """One provider-reported material feed or tray."""

    slot_key: str
    label: str
    state: str
    material_type: str | None = None
    material_brand: str | None = None
    color_hex: str | None = None
    tray_uuid: str | None = None
    tray_info_idx: str | None = None
    remain_percent: float | None = None
    external_spool_id: int | None = None
    tool_key: str | None = None


@dataclass(frozen=True)
class ToolSnapshot:
    """One provider-reported tool and its currently installed nozzle."""

    tool_key: str
    label: str
    nozzle_diameter_mm: int | float | None = None


def _material_slots(raw: object) -> tuple[MaterialSlotSnapshot, ...]:
    rows: list[MaterialSlotSnapshot] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            source = _mapping(item)
            slot_key = _optional_str(source.get("slot_key"))
            label = _optional_str(source.get("label"))
            state = _optional_str(source.get("state"))
            if slot_key and label and state:
                rows.append(
                    MaterialSlotSnapshot(
                        slot_key=slot_key,
                        label=label,
                        state=state,
                        material_type=_optional_str(source.get("material_type")),
                        material_brand=_optional_str(source.get("material_brand")),
                        color_hex=_optional_str(source.get("color_hex")),
                        tray_uuid=_optional_str(source.get("tray_uuid")),
                        tray_info_idx=_optional_str(source.get("tray_info_idx")),
                        remain_percent=_optional_number(source.get("remain_percent")),
                        external_spool_id=_optional_int(
                            source.get("external_spool_id")
                        ),
                        tool_key=_optional_str(source.get("tool_key")),
                    )
                )
    return tuple(rows)


def _material_tools(raw: object) -> tuple[ToolSnapshot, ...]:
    rows: list[ToolSnapshot] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            source = _mapping(item)
            tool_key = _optional_str(source.get("tool_key"))
            label = _optional_str(source.get("label"))
            if tool_key and label:
                rows.append(
                    ToolSnapshot(
                        tool_key=tool_key,
                        label=label,
                        nozzle_diameter_mm=_optional_number(
                            source.get("nozzle_diameter_mm")
                        ),
                    )
                )
    return tuple(rows)


@dataclass(frozen=True)
class PrinterSnapshot:
    """Immutable printer state independent of a provider wire protocol."""

    print: PrintSnapshot = field(default_factory=PrintSnapshot)
    temperatures: Mapping[str, TemperatureSnapshot] = field(default_factory=dict)
    position: tuple[int | float, ...] | None = None
    homed_axes: str | None = None
    webhook_state: str | None = None
    webhook_message: str | None = None
    material_slots: tuple[MaterialSlotSnapshot, ...] = ()
    material_tools: tuple[ToolSnapshot, ...] = ()
    extra: Mapping[str, FrozenValue] = field(default_factory=dict)
    toolhead_extra: Mapping[str, FrozenValue] = field(default_factory=dict)
    webhook_extra: Mapping[str, FrozenValue] = field(default_factory=dict)
    gcode_move: GcodeMoveSnapshot = field(default_factory=GcodeMoveSnapshot)
    fan_speed: int | float | None = None
    axis_minimum: tuple[int | float, ...] | None = None
    axis_maximum: tuple[int | float, ...] | None = None
    active_extruder: str | None = None
    _legacy_payload: Mapping[str, FrozenValue] | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        frozen_temperatures = MappingProxyType(dict(self.temperatures))
        object.__setattr__(self, "temperatures", frozen_temperatures)
        object.__setattr__(self, "material_slots", tuple(self.material_slots))
        object.__setattr__(self, "material_tools", tuple(self.material_tools))
        if self.position is not None:
            object.__setattr__(self, "position", tuple(self.position))
        if self.axis_minimum is not None:
            object.__setattr__(self, "axis_minimum", tuple(self.axis_minimum))
        if self.axis_maximum is not None:
            object.__setattr__(self, "axis_maximum", tuple(self.axis_maximum))
        object.__setattr__(self, "extra", _freeze_mapping(self.extra))
        object.__setattr__(self, "toolhead_extra", _freeze_mapping(self.toolhead_extra))
        object.__setattr__(self, "webhook_extra", _freeze_mapping(self.webhook_extra))
        if self._legacy_payload is not None:
            object.__setattr__(
                self, "_legacy_payload", _freeze_mapping(self._legacy_payload)
            )

    @property
    def state(self) -> str | None:
        return self.print.state

    @property
    def filename(self) -> str | None:
        return self.print.filename

    @property
    def progress(self) -> int | float | None:
        return self.print.progress

    @property
    def bed(self) -> TemperatureSnapshot | None:
        return self.temperatures.get("heater_bed")

    @property
    def chamber(self) -> TemperatureSnapshot | None:
        sensor = self.temperatures.get(CHAMBER_SENSOR, self.temperatures.get("chamber"))
        if sensor is not None and sensor.temperature is not None:
            return sensor
        return self.temperatures.get(CHAMBER_HEATER, sensor)

    @property
    def extruder(self) -> TemperatureSnapshot | None:
        return self.temperatures.get("extruder")

    @property
    def raw_payload(self) -> Mapping[str, FrozenValue]:
        """Immutable legacy representation, including unknown fields."""

        if self._legacy_payload is not None:
            return self._legacy_payload
        return _freeze_mapping(self.to_legacy_payload())

    @classmethod
    def from_legacy_payload(cls, payload: dict[str, Any]) -> PrinterSnapshot:
        """Parse either a status object or the legacy ``result.status`` envelope."""

        status: Mapping[str, Any] = payload
        result = _mapping(payload.get("result"))
        wrapped_status = result.get("status")
        if isinstance(wrapped_status, Mapping):
            status = wrapped_status

        print_stats = _mapping(status.get("print_stats"))
        storage = _mapping(status.get("virtual_sdcard"))
        toolhead = _mapping(status.get("toolhead"))
        webhooks = _mapping(status.get("webhooks"))
        gcode_move = _mapping(status.get("gcode_move"))
        fan = _mapping(status.get("fan"))

        print_snapshot = PrintSnapshot(
            state=_optional_str(print_stats.get("state")),
            filename=_optional_str(print_stats.get("filename")),
            progress=_optional_number(storage.get("progress")),
            print_duration=_optional_number(print_stats.get("print_duration")),
            total_duration=_optional_number(print_stats.get("total_duration")),
            remaining_minutes=telemetry_counter(print_stats.get("remaining_minutes")),
            filament_used=_optional_number(print_stats.get("filament_used")),
            slicer_filament_g=_optional_number(print_stats.get("slicer_filament_g")),
            message=_optional_str(print_stats.get("message")),
            file_position=_optional_number(storage.get("file_position")),
            file_size=_optional_number(storage.get("file_size")),
            external_display_name=_optional_str(
                print_stats.get("external_display_name")
            ),
            external_task_id=_optional_str(print_stats.get("external_task_id")),
            external_subtask_id=_optional_str(print_stats.get("external_subtask_id")),
            external_project_id=_optional_str(print_stats.get("external_project_id")),
            external_profile_id=_optional_str(print_stats.get("external_profile_id")),
            external_gcode_file=_optional_str(print_stats.get("external_gcode_file")),
            external_artifact_path=_optional_str(
                print_stats.get("external_artifact_path")
            ),
            external_plate_index=telemetry_counter(
                print_stats.get("external_plate_index")
            ),
            external_current_layer=telemetry_counter(
                print_stats.get("external_current_layer")
            ),
            external_total_layers=telemetry_counter(
                print_stats.get("external_total_layers")
            ),
            external_nozzle_diameter=telemetry_diameter(
                print_stats.get("external_nozzle_diameter")
            ),
            run_id=_optional_str(print_stats.get("run_id")),
            run_started_at=_optional_number(print_stats.get("run_started_at")),
            extra=_extra(print_stats, _PRINT_FIELDS),
            storage_extra=_extra(storage, _STORAGE_FIELDS),
        )

        temperatures: dict[str, TemperatureSnapshot] = {}
        temperature_keys = {
            key
            for key in status
            if key in {"heater_bed", "extruder", CHAMBER_HEATER}
            or key.startswith("temperature_sensor ")
        }
        for key in temperature_keys:
            source = _mapping(status.get(key))
            temperatures[key] = TemperatureSnapshot(
                temperature=_optional_number(source.get("temperature")),
                target=_optional_number(source.get("target")),
                extra=_extra(source, _TEMPERATURE_FIELDS),
                can_extrude=_optional_bool(source.get("can_extrude")),
            )

        known_top_level = frozenset(
            {
                "print_stats",
                "virtual_sdcard",
                "toolhead",
                "webhooks",
                "material_slots",
                "material_tools",
                *temperature_keys,
            }
        )
        extra = {
            key: value for key, value in status.items() if key not in known_top_level
        }
        for name, source, fields in (
            ("gcode_move", gcode_move, _GCODE_MOVE_FIELDS),
            ("fan", fan, frozenset({"speed"})),
        ):
            remaining = _extra(source, fields)
            if remaining:
                extra[name] = remaining
            else:
                extra.pop(name, None)
        return cls(
            print=print_snapshot,
            temperatures=temperatures,
            position=_optional_position(toolhead.get("position")),
            homed_axes=_optional_str(toolhead.get("homed_axes")),
            webhook_state=_optional_str(webhooks.get("state")),
            webhook_message=_optional_str(webhooks.get("state_message")),
            material_slots=_material_slots(status.get("material_slots")),
            material_tools=_material_tools(status.get("material_tools")),
            extra=extra,
            toolhead_extra=_extra(toolhead, _TOOLHEAD_FIELDS),
            webhook_extra=_extra(webhooks, _WEBHOOK_FIELDS),
            _legacy_payload=_freeze_mapping(payload),
            gcode_move=GcodeMoveSnapshot(
                position=_optional_position(gcode_move.get("gcode_position")),
                speed_factor=_optional_number(gcode_move.get("speed_factor")),
                extrude_factor=_optional_number(gcode_move.get("extrude_factor")),
                absolute_coordinates=_optional_bool(
                    gcode_move.get("absolute_coordinates")
                ),
                absolute_extrude=_optional_bool(gcode_move.get("absolute_extrude")),
            ),
            fan_speed=_optional_number(fan.get("speed")),
            axis_minimum=_optional_position(toolhead.get("axis_minimum")),
            axis_maximum=_optional_position(toolhead.get("axis_maximum")),
            active_extruder=_optional_str(toolhead.get("extruder")),
        )

    def to_legacy_payload(self) -> dict[str, Any]:
        """Return a defensive mutable copy in the original legacy shape."""

        if self._legacy_payload is not None:
            return cast(dict[str, Any], _thaw(self._legacy_payload))
        return self._build_legacy_status()

    def _build_legacy_status(self) -> dict[str, Any]:
        status = cast(dict[str, Any], _thaw(self.extra))
        print_stats = cast(dict[str, Any], _thaw(self.print.extra))
        _put_not_none(
            print_stats,
            state=self.print.state,
            filename=self.print.filename,
            print_duration=self.print.print_duration,
            total_duration=self.print.total_duration,
            remaining_minutes=self.print.remaining_minutes,
            filament_used=self.print.filament_used,
            slicer_filament_g=self.print.slicer_filament_g,
            message=self.print.message,
            external_display_name=self.print.external_display_name,
            external_task_id=self.print.external_task_id,
            external_subtask_id=self.print.external_subtask_id,
            external_project_id=self.print.external_project_id,
            external_profile_id=self.print.external_profile_id,
            external_gcode_file=self.print.external_gcode_file,
            external_artifact_path=self.print.external_artifact_path,
            external_plate_index=self.print.external_plate_index,
            external_current_layer=self.print.external_current_layer,
            external_total_layers=self.print.external_total_layers,
            external_nozzle_diameter=self.print.external_nozzle_diameter,
            run_id=self.print.run_id,
            run_started_at=self.print.run_started_at,
        )
        if print_stats:
            status["print_stats"] = print_stats

        storage = cast(dict[str, Any], _thaw(self.print.storage_extra))
        _put_not_none(
            storage,
            progress=self.print.progress,
            file_position=self.print.file_position,
            file_size=self.print.file_size,
        )
        if storage:
            status["virtual_sdcard"] = storage

        for key, snapshot in self.temperatures.items():
            temperature = cast(dict[str, Any], _thaw(snapshot.extra))
            _put_not_none(
                temperature,
                temperature=snapshot.temperature,
                target=snapshot.target,
                can_extrude=snapshot.can_extrude,
            )
            status[key] = temperature

        toolhead = cast(dict[str, Any], _thaw(self.toolhead_extra))
        if self.position is not None:
            toolhead["position"] = list(self.position)
        _put_not_none(
            toolhead, homed_axes=self.homed_axes, extruder=self.active_extruder
        )
        if self.axis_minimum is not None:
            toolhead["axis_minimum"] = list(self.axis_minimum)
        if self.axis_maximum is not None:
            toolhead["axis_maximum"] = list(self.axis_maximum)
        if toolhead:
            status["toolhead"] = toolhead

        move = status.pop("gcode_move", {})
        _put_not_none(
            move,
            speed_factor=self.gcode_move.speed_factor,
            extrude_factor=self.gcode_move.extrude_factor,
            absolute_coordinates=self.gcode_move.absolute_coordinates,
            absolute_extrude=self.gcode_move.absolute_extrude,
        )
        if self.gcode_move.position is not None:
            move["gcode_position"] = list(self.gcode_move.position)
        if move:
            status["gcode_move"] = move
        if self.fan_speed is not None:
            status.setdefault("fan", {})["speed"] = self.fan_speed

        webhooks = cast(dict[str, Any], _thaw(self.webhook_extra))
        _put_not_none(
            webhooks,
            state=self.webhook_state,
            state_message=self.webhook_message,
        )
        if webhooks:
            status["webhooks"] = webhooks
        if self.material_slots:
            status["material_slots"] = [
                {
                    key: value
                    for key, value in {
                        "slot_key": row.slot_key,
                        "label": row.label,
                        "state": row.state,
                        "material_type": row.material_type,
                        "material_brand": row.material_brand,
                        "color_hex": row.color_hex,
                        "tray_uuid": row.tray_uuid,
                        "tray_info_idx": row.tray_info_idx,
                        "remain_percent": row.remain_percent,
                        "external_spool_id": row.external_spool_id,
                        "tool_key": row.tool_key,
                    }.items()
                    if value is not None
                }
                for row in self.material_slots
            ]
        if self.material_tools:
            status["material_tools"] = [
                {
                    key: value
                    for key, value in {
                        "tool_key": row.tool_key,
                        "label": row.label,
                        "nozzle_diameter_mm": row.nozzle_diameter_mm,
                    }.items()
                    if value is not None
                }
                for row in self.material_tools
            ]
        return status


def telemetry_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError, OverflowError:
        return None
    return number if isfinite(number) else None


def telemetry_diameter(value: object) -> float | None:
    diameter = telemetry_number(value)
    return diameter if diameter is not None and diameter > 0 else None


def telemetry_counter(value: object) -> int | None:
    """Printer counters must fit a nonnegative signed 32-bit integer."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, str):
        try:
            number = Decimal(value)
        except InvalidOperation:
            return None
        if not number.is_finite() or number != number.to_integral_value():
            return None
        return int(number) if 0 <= number < 2**31 else None
    if isinstance(value, float) and not value.is_integer():
        return None
    return int(value) if 0 <= value < 2**31 else None


def remaining_minutes(seconds: object) -> int | None:
    """Keep a positive printer countdown visible through its last partial minute."""
    duration = telemetry_number(seconds)
    if duration is None or not 0 <= duration < 2**31:
        return None
    return ceil(duration / 60)


def progress_fraction(value: object) -> float | None:
    percent = telemetry_number(value)
    if percent is None:
        return None
    return max(0.0, min(1.0, percent / 100.0))


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_number(value: object) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) or (isinstance(value, float) and isfinite(value)):
        return value
    return None


def _optional_bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _optional_position(value: object) -> tuple[int | float, ...] | None:
    if not isinstance(value, (list, tuple)):
        return None
    if any(_optional_number(item) is None for item in value):
        return None
    return tuple(value)


def _put_not_none(destination: dict[str, Any], **values: object) -> None:
    destination.update(
        {key: value for key, value in values.items() if value is not None}
    )
