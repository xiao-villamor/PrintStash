"""A bounded projection of Bambu/Orca project settings, without executing G-code.

The reader uses saved settings and slice metadata, the root model header and
an embedded conversion report when present. Values describe the saved
project, not effective per-object overrides, measured results, or printer
compatibility. Unknown dialects and missing estimates are never filled from
provider metadata.
"""

from __future__ import annotations

import json
import math
import re
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from app.modules.media import project_report
from app.modules.media import three_mf_package as package

PROJECT_SETTINGS = package.PROJECT_SETTINGS
SLICE_INFO = "Metadata/slice_info.config"
_ATTACHMENTS = "auxiliaries/"
MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 64
MAX_TEXT = 512
# The model's metadata precedes its resources; the slicers write the
# application within the first few hundred bytes.
MAX_MODEL_HEAD_BYTES = 1024 * 1024
# Orca 2.4+ writes a Bambu compatibility version separately from its own.
_ORCA_COMPATIBILITY_VERSIONS = {b"02.06.00.51", b"02.08.01.55"}
_UNPADDED_ORCA_ALIAS = re.compile(rb"2\.3\.[012](?:[-+][0-9A-Za-z.+-]+)?")
_ORCA_VERSION = re.compile(rb"[1-9]\d*\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")
_BAMBU_VERSION = re.compile(rb"0\d(?:\.\d{2}){3}")


class ProjectSlicer(StrEnum):
    """The slicers whose projects PrintStash can tell apart and convert."""

    BAMBU_STUDIO = "bambu_studio"
    ORCA_SLICER = "orca_slicer"


class OtherSlicer(StrEnum):
    PRUSA_SLICER = "prusa_slicer"
    CREALITY_PRINT = "creality_print"
    CURA = "cura"


_OTHER_APPLICATIONS = (
    (re.compile(rb"PrusaSlicer-(.+)"), OtherSlicer.PRUSA_SLICER),
    (re.compile(rb"Creality_Print V(.+)"), OtherSlicer.CREALITY_PRINT),
    (re.compile(rb"Cura(?:_SteamEngine)?[ -](.+)"), OtherSlicer.CURA),
)


@dataclass(frozen=True)
class SlicerIdentity:
    family: ProjectSlicer | OtherSlicer
    version: str | None


class ProfileFailure(StrEnum):
    MALFORMED = "project_profile_malformed"
    LIMITS = "project_profile_limits"
    SLICER_IDENTITY_AMBIGUOUS = "slicer_identity_ambiguous"


class ProfileError(Exception):
    def __init__(self, failure: ProfileFailure):
        self.failure = failure
        super().__init__(failure.value)


@dataclass(frozen=True)
class PlateEstimate:
    number: int
    estimated_seconds: float | None
    filament_grams: float | None


@dataclass(frozen=True)
class EmbeddedConversion:
    """Conversion provenance claimed by the uploaded package."""

    direction: project_report.ConversionDirection
    digest: str


@dataclass(frozen=True)
class ProjectProfile:
    name: str | None
    printer: str | None
    materials: tuple[str, ...]
    nozzle_diameters_mm: tuple[float, ...]
    layer_height_mm: float | None
    wall_loops: int | None
    infill_percent: float | None
    plates: tuple[PlateEstimate, ...]
    # The slicer that saved the project, when it is one PrintStash converts.
    slicer: ProjectSlicer | None
    slicer_version: str | None = None
    embedded_conversion: EmbeddedConversion | None = None


def _text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProfileError(ProfileFailure.MALFORMED)
    if len(value) > MAX_TEXT:
        raise ProfileError(ProfileFailure.LIMITS)
    return value.strip() or None


def _number(value: object, *, maximum: float) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, float, int)):
        raise ProfileError(ProfileFailure.MALFORMED)
    if isinstance(value, str) and len(value) > MAX_TEXT:
        raise ProfileError(ProfileFailure.LIMITS)
    try:
        result = float(value)
    except ValueError:
        raise ProfileError(ProfileFailure.MALFORMED) from None
    if not math.isfinite(result) or not 0 <= result <= maximum:
        raise ProfileError(ProfileFailure.MALFORMED)
    return result


def _items(value: object) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ProfileError(ProfileFailure.MALFORMED)
    if len(value) > MAX_ITEMS:
        raise ProfileError(ProfileFailure.LIMITS)
    return value


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProfileError(ProfileFailure.MALFORMED)
        result[key] = value
    return result


def _invalid_constant(_: str) -> None:
    raise ProfileError(ProfileFailure.MALFORMED)


def _read(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if (
        info.file_size > MAX_BYTES
        or info.file_size > max(info.compress_size, 1) * package.MAX_COMPRESSION_RATIO
    ):
        raise ProfileError(ProfileFailure.LIMITS)
    with archive.open(info) as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) != info.file_size:
        raise ProfileError(ProfileFailure.MALFORMED)
    return data


def _plates(data: bytes) -> tuple[PlateEstimate, ...]:
    import lxml.etree as etree

    if package.declares_dtd(data):
        raise ProfileError(ProfileFailure.MALFORMED)
    try:
        root = etree.fromstring(
            data,
            etree.XMLParser(
                resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
            ),
        )
    except etree.XMLSyntaxError:
        raise ProfileError(ProfileFailure.MALFORMED) from None
    if root.tag != "config":
        raise ProfileError(ProfileFailure.MALFORMED)
    elements = root.findall("plate")
    if len(elements) > MAX_ITEMS:
        raise ProfileError(ProfileFailure.LIMITS)
    result = []
    seen = set()
    for element in elements:
        values = _object(
            [
                (item.get("key"), item.get("value"))
                for item in element.findall("metadata")
                if item.get("key") in {"index", "prediction", "weight"}
            ]
        )
        number = _number(values.get("index"), maximum=MAX_ITEMS)
        if number is None or number < 1 or not number.is_integer() or number in seen:
            raise ProfileError(ProfileFailure.MALFORMED)
        seen.add(number)
        result.append(
            PlateEstimate(
                number=int(number),
                estimated_seconds=_number(
                    values.get("prediction"), maximum=1_000_000_000
                ),
                filament_grams=_number(values.get("weight"), maximum=1_000_000_000),
            )
        )
    return tuple(sorted(result, key=lambda plate: plate.number))


def _identity_metadata(head: bytes) -> dict[str, set[bytes]]:
    import lxml.etree as etree

    parser = etree.XMLPullParser(
        events=("start", "end"),
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
    )
    fields: dict[str, set[bytes]] = {"Application": set(), "OrcaSlicer": set()}
    root = None
    namespace = ""
    for offset in range(0, len(head), 4096):
        parser.feed(head[offset : offset + 4096])
        for event, element in parser.read_events():
            if root is None:
                root_name = etree.QName(element)
                if root_name.localname != "model":
                    return fields
                root = element
                namespace = f"{{{root_name.namespace}}}" if root_name.namespace else ""
                continue
            if event == "end" and element is root:
                return fields
            if element.getparent() is not root:
                continue
            if event == "start" and element.tag == f"{namespace}resources":
                return fields
            if event == "end" and element.tag == f"{namespace}metadata":
                name = element.get("name")
                if name in fields:
                    value = element.text or ""
                    if len(value) > 128 or not value.isascii() or len(element):
                        raise ProfileError(ProfileFailure.SLICER_IDENTITY_AMBIGUOUS)
                    fields[name].add(value.strip().encode("ascii"))
    if len(head) == MAX_MODEL_HEAD_BYTES:
        raise ProfileError(ProfileFailure.SLICER_IDENTITY_AMBIGUOUS)
    parser.close()
    return fields


def _slicer(
    archive: zipfile.ZipFile,
    names: dict[str, zipfile.ZipInfo],
    settings: dict[str, object],
) -> SlicerIdentity | None:
    """Resolve the writer from root metadata and saved settings representations."""
    models = sorted(name for name in names if name.lower().endswith(".model"))
    if not models:
        return None
    try:
        root = names[package.root_part(archive, names, models)]
    except package.Ambiguous:
        return None
    with archive.open(root) as stream:
        head = stream.read(MAX_MODEL_HEAD_BYTES)
    if package.declares_dtd(head):
        raise ProfileError(ProfileFailure.MALFORMED)
    import lxml.etree as etree

    try:
        tags = _identity_metadata(head)
    except etree.XMLSyntaxError:
        raise ProfileError(ProfileFailure.MALFORMED) from None
    applications, orca_versions = tags["Application"], tags["OrcaSlicer"]
    ambiguous = ProfileFailure.SLICER_IDENTITY_AMBIGUOUS
    if len(applications) > 1 or len(orca_versions) > 1:
        raise ProfileError(ambiguous)
    cura_workspace = any(name.startswith("Cura/") for name in names)
    if not applications:
        if orca_versions:
            raise ProfileError(ambiguous)
        return SlicerIdentity(OtherSlicer.CURA, None) if cura_workspace else None

    (application,) = applications
    for pattern, other in _OTHER_APPLICATIONS:
        matched = pattern.fullmatch(application)
        if matched:
            if orca_versions or (cura_workspace and other is not OtherSlicer.CURA):
                raise ProfileError(ambiguous)
            return SlicerIdentity(other, matched[1].decode("ascii"))
    if application == b"Cura" or (not application and cura_workspace):
        if orca_versions:
            raise ProfileError(ambiguous)
        return SlicerIdentity(OtherSlicer.CURA, None)
    if cura_workspace:
        raise ProfileError(ambiguous)
    name, _, version = application.partition(b"-")
    if name == b"OrcaSlicer" or (
        name == b"BambuStudio" and _UNPADDED_ORCA_ALIAS.fullmatch(version)
    ):
        family = ProjectSlicer.ORCA_SLICER
        if version and not _ORCA_VERSION.fullmatch(version):
            raise ProfileError(ambiguous)
        if orca_versions and orca_versions != {version}:
            raise ProfileError(ambiguous)
    elif name == b"BambuStudio" and _BAMBU_VERSION.fullmatch(version):
        if orca_versions:
            if version not in _ORCA_COMPATIBILITY_VERSIONS:
                raise ProfileError(ambiguous)
            (version,) = orca_versions
            if not _ORCA_VERSION.fullmatch(version):
                raise ProfileError(ambiguous)
            family = ProjectSlicer.ORCA_SLICER
        else:
            family = ProjectSlicer.BAMBU_STUDIO
    else:
        if orca_versions:
            raise ProfileError(ambiguous)
        return None

    saved_version = settings.get("version")
    application_version = application.partition(b"-")[2].decode("ascii")
    if (
        name == b"BambuStudio"
        and isinstance(saved_version, str)
        and saved_version != application_version
    ):
        raise ProfileError(ambiguous)

    shell = settings.get("ensure_vertical_shell_thickness")
    orca_dialect = (
        "adaptive_pressure_advance" in settings
        or shell in ("ensure_all", "ensure_moderate", "ensure_critical_only", "none")
        or any(
            isinstance(width, str) and width.endswith("%")
            for width in (
                settings.get("skin_infill_line_width"),
                settings.get("skeleton_infill_line_width"),
            )
        )
    )
    bambu_dialect = "conformal_infill" in settings or shell in (
        "enabled",
        "disabled",
        "partial",
    )
    if (orca_dialect and family is not ProjectSlicer.ORCA_SLICER) or (
        bambu_dialect and family is not ProjectSlicer.BAMBU_STUDIO
    ):
        raise ProfileError(ambiguous)
    return SlicerIdentity(family, version.decode("ascii") if version else None)


_MALFORMED = (
    zipfile.BadZipFile,
    ValueError,
    UnicodeError,
    RecursionError,
    RuntimeError,
    NotImplementedError,
)


@contextmanager
def _package(
    path: Path,
) -> Iterator[tuple[zipfile.ZipFile, dict[str, zipfile.ZipInfo]]]:
    """The archive and its entries by name, inside the reader's envelope."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > package.MAX_ENTRIES:
                raise ProfileError(ProfileFailure.LIMITS)
            names = {entry.filename: entry for entry in entries}
            parts = [
                name
                for name in (entry.filename.casefold() for entry in entries)
                if not name.startswith(_ATTACHMENTS)
            ]
            if len(set(parts)) != len(parts):
                raise ProfileError(ProfileFailure.MALFORMED)
            yield archive, names
    except _MALFORMED:
        raise ProfileError(ProfileFailure.MALFORMED) from None


def project_settings(
    archive: zipfile.ZipFile, project: zipfile.ZipInfo
) -> dict[str, object]:
    settings = json.loads(
        _read(archive, project),
        object_pairs_hook=_object,
        parse_constant=_invalid_constant,
    )
    if not isinstance(settings, dict):
        raise ProfileError(ProfileFailure.MALFORMED)
    return settings


def read_slicer_identity(path: Path) -> SlicerIdentity | None:
    """The family and version of the slicer that saved this project."""
    with _package(path) as (archive, names):
        if project_report.REPORT_NAME in names:
            return None
        project = names.get(PROJECT_SETTINGS)
        return _slicer(
            archive, names, project_settings(archive, project) if project else {}
        )


def read_slicer(path: Path) -> ProjectSlicer | None:
    """The supported slicer family that saved this project."""
    identity = read_slicer_identity(path)
    return (
        identity.family
        if identity and isinstance(identity.family, ProjectSlicer)
        else None
    )


def read_profile(path: Path) -> ProjectProfile | None:
    """Read explicit settings, or None when the recognized metadata is absent."""
    result = inspect_profile(path)
    return None if isinstance(result, package.NoProjectMetadata) else result


def inspect_profile(path: Path) -> ProjectProfile | package.NoProjectMetadata | None:
    """Keep conclusive directory evidence for the derivative producer."""
    with _package(path) as (archive, names):
        project = names.get(PROJECT_SETTINGS)
        if project is None:
            return package.missing_project_metadata(names, len(archive.infolist()))
        settings = project_settings(archive, project)
        slices = names.get(SLICE_INFO)
        plates = _plates(_read(archive, slices)) if slices is not None else ()
        provenance = None
        if project_report.REPORT_NAME in names:
            try:
                report, digest = project_report.read(archive)
                provenance = EmbeddedConversion(report.direction, digest)
            except ValueError:
                # Uploaded report claims do not affect the saved settings read.
                pass
        identity = _slicer(archive, names, settings) if provenance is None else None
        materials = tuple(
            material
            for item in _items(settings.get("filament_type"))
            if (material := _text(item)) is not None
        )
        nozzles = tuple(
            diameter
            for item in _items(settings.get("nozzle_diameter"))
            if (diameter := _number(item, maximum=100)) is not None
        )
        walls = _number(settings.get("wall_loops"), maximum=10_000)
        if walls is not None and not walls.is_integer():
            raise ProfileError(ProfileFailure.MALFORMED)
        infill = settings.get("sparse_infill_density")
        if isinstance(infill, str):
            infill = infill.removesuffix("%")
        return ProjectProfile(
            name=_text(settings.get("print_settings_id")),
            printer=_text(settings.get("printer_model")),
            materials=materials,
            nozzle_diameters_mm=nozzles,
            layer_height_mm=_number(settings.get("layer_height"), maximum=100),
            wall_loops=int(walls) if walls is not None else None,
            infill_percent=_number(infill, maximum=100),
            plates=plates,
            slicer=identity.family
            if identity and isinstance(identity.family, ProjectSlicer)
            else None,
            slicer_version=identity.version if identity else None,
            embedded_conversion=provenance,
        )
