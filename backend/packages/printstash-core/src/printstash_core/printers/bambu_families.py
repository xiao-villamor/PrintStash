"""What PrintStash knows about each Bambu Lab family, found by serial number."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from enum import IntEnum, StrEnum
from types import MappingProxyType

from .bambu_start_options import StartOption
from .models import Capability, ProviderCapabilities

_MAKER = "Bambu Lab "


class StartAddress(StrEnum):
    """How a family names an uploaded file in its start command."""

    SD_CARD = "file:///sdcard/cache/"
    STORAGE = "ftp:///cache/"


class BuiltInCamera(StrEnum):
    CHAMBER_JPEG = "chamber_jpeg"
    RTSP = "rtsp"


class AmsKind(IntEnum):
    """An AMS whose trays PrintStash can assign, by the number its report carries."""

    STANDARD = 1
    LITE = 2
    PRO_2 = 3


_ANY_MODEL = frozenset({StartOption.BED_LEVELLING, StartOption.TIMELAPSE})
_FLOW_SENSOR = _ANY_MODEL | {StartOption.FLOW_CALIBRATION}
_LIDAR = _FLOW_SENSOR | {StartOption.FIRST_LAYER_INSPECTION}


class StartBlock(StrEnum):
    """Why PrintStash never starts a print on a printer."""

    SEVERAL_NOZZLES = "bambu_several_nozzles_unsupported"
    UNKNOWN_MODEL = "bambu_model_unknown"


@dataclass(frozen=True)
class BambuFamily:
    serial_prefix: str
    model: str
    codes: tuple[str, ...]
    start_address: StartAddress
    camera: BuiltInCamera
    assignable_ams: AmsKind | None = None
    several_nozzles: bool = False
    chamber_sensor: bool = True
    start_options: frozenset[StartOption] = _ANY_MODEL

    @property
    def name(self) -> str:
        return f"{_MAKER}{self.model}"


FAMILIES = (
    BambuFamily(
        "00M",
        "X1 Carbon",
        ("BL-P001", "3DPrinter-X1-Carbon"),
        StartAddress.SD_CARD,
        BuiltInCamera.RTSP,
        AmsKind.STANDARD,
        start_options=_LIDAR,
    ),
    BambuFamily(
        "00W",
        "X1",
        ("BL-P002", "3DPrinter-X1"),
        StartAddress.SD_CARD,
        BuiltInCamera.RTSP,
        AmsKind.STANDARD,
        start_options=_LIDAR,
    ),
    BambuFamily(
        "03W",
        "X1E",
        ("C13",),
        StartAddress.SD_CARD,
        BuiltInCamera.RTSP,
        AmsKind.STANDARD,
        start_options=_LIDAR,
    ),
    BambuFamily(
        "01S",
        "P1P",
        ("C11",),
        StartAddress.SD_CARD,
        BuiltInCamera.CHAMBER_JPEG,
        AmsKind.STANDARD,
        chamber_sensor=False,
    ),
    BambuFamily(
        "01P",
        "P1S",
        ("C12",),
        StartAddress.SD_CARD,
        BuiltInCamera.CHAMBER_JPEG,
        AmsKind.STANDARD,
        chamber_sensor=False,
    ),
    BambuFamily(
        "030",
        "A1 mini",
        ("N1",),
        StartAddress.SD_CARD,
        BuiltInCamera.CHAMBER_JPEG,
        AmsKind.LITE,
        chamber_sensor=False,
        start_options=_FLOW_SENSOR,
    ),
    BambuFamily(
        "039",
        "A1",
        ("N2S",),
        StartAddress.SD_CARD,
        BuiltInCamera.CHAMBER_JPEG,
        AmsKind.LITE,
        chamber_sensor=False,
        start_options=_FLOW_SENSOR,
    ),
    BambuFamily(
        "26A",
        "A2L",
        ("N9",),
        StartAddress.SD_CARD,
        BuiltInCamera.CHAMBER_JPEG,
        chamber_sensor=False,
    ),
    BambuFamily(
        "22E",
        "P2S",
        ("N7",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        AmsKind.PRO_2,
        start_options=_FLOW_SENSOR,
    ),
    BambuFamily(
        "093",
        "H2S",
        ("O1S",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        AmsKind.PRO_2,
        start_options=_FLOW_SENSOR,
    ),
    BambuFamily(
        "094",
        "H2D",
        ("O1D",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
    BambuFamily(
        "239",
        "H2D Pro",
        ("O1E",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
    BambuFamily(
        "31B",
        "H2C",
        ("O1C", "O1C2"),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
    BambuFamily(
        "20P",
        "X2D",
        ("N6",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
    BambuFamily(
        "32X",
        "H3C",
        ("N10",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
    BambuFamily(
        "331",
        "P3C",
        ("N11",),
        StartAddress.STORAGE,
        BuiltInCamera.RTSP,
        several_nozzles=True,
    ),
)

_BY_PREFIX = MappingProxyType({family.serial_prefix: family for family in FAMILIES})


def _by_code() -> Iterator[tuple[str, BambuFamily]]:
    for family in FAMILIES:
        for code in family.codes:
            yield code.casefold(), family


_BY_CODE = MappingProxyType(dict(_by_code()))


def family_of(serial: str) -> BambuFamily | None:
    return _BY_PREFIX.get(serial.strip()[:3].upper())


def family_named_by(code: str) -> BambuFamily | None:
    """The family behind a code that printers announce and slicers store."""
    return _BY_CODE.get(code.strip().casefold())


def has_chamber_sensor(serial: str) -> bool:
    """Whether the model measures its chamber. The others report a constant."""
    family = family_of(serial)
    return family is not None and family.chamber_sensor


def start_block(serial: str) -> StartBlock | None:
    family = family_of(serial)
    if family is None:
        return StartBlock.UNKNOWN_MODEL
    return StartBlock.SEVERAL_NOZZLES if family.several_nozzles else None


def start_options(serial: str) -> frozenset[StartOption]:
    """The options a person can choose when this printer starts a project."""
    family = family_of(serial)
    if family is None or family.several_nozzles:
        return frozenset()
    return family.start_options


def family_capabilities(
    serial: str, provider: ProviderCapabilities
) -> ProviderCapabilities:
    """What the provider offers on this printer."""
    if start_block(serial) is None:
        return provider
    return replace(provider, supported=provider.supported - {Capability.START})
