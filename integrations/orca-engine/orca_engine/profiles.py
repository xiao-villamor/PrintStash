"""Resolve a pinned operator bundle before any source can reach the executable."""

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from .expert import SUPPORT_SELECTORS, apply_expert, describe_expert
from .files import MIB, json_object, read_regular
from .settings import LAYER_HEIGHTS_MM, apply_settings, read_settings

_CHANGE_TEMPLATES = {
    "0.4": "4cc612835c7552556046918838b9db993ddbbe0090cbb6057f8bfb3ababce689",
    "0.6": "8850b7fa833dfe338d0df762503bdd856becb10a75c9c15463e4344339b54144",
}
NOZZLE_MM3 = 107


class Kind(StrEnum):
    MACHINE = "machine"
    PROCESS = "process"
    FILAMENT = "filament"


@dataclass(frozen=True)
class Rectangle:
    left: float
    front: float
    right: float
    back: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def depth(self) -> float:
        return self.back - self.front

    def overlaps(self, other: "Rectangle", gap: float = 0) -> bool:
        return (
            self.right + gap > other.left
            and other.right + gap > self.left
            and self.back + gap > other.front
            and other.back + gap > self.front
        )


@dataclass(frozen=True)
class Exclusion(Rectangle):
    bottom: float
    top: float


@dataclass(frozen=True)
class Bed:
    bounds: Rectangle
    height: float
    exclusions: tuple[Exclusion, ...]
    tool_offset: tuple[float, float]

    @property
    def origin_x(self) -> float:
        return self.bounds.left - self.tool_offset[0]

    @property
    def origin_y(self) -> float:
        return self.bounds.front - self.tool_offset[1]

    def describe(self) -> dict:
        cx = self.bounds.left + self.bounds.width / 2
        cy = self.bounds.front + self.bounds.depth / 2
        return {
            "width": self.bounds.width,
            "depth": self.bounds.depth,
            "height": self.height,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "exclusions": [
                {
                    "left": zone.left - cx,
                    "front": zone.front - cy,
                    "right": zone.right - cx,
                    "back": zone.back - cy,
                }
                for zone in self.exclusions
            ],
        }


MAX_LEVELS = 12
BUILD_SURFACES = {
    "Cool Plate": "cool_plate_temp",
    "Textured PEI Plate": "textured_plate_temp",
}


def _name(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 160
        or not value.isprintable()
    ):
        raise ValueError(f"Invalid {field}")
    return value


def reject_connections(settings: dict) -> None:
    for key in (
        "print_host",
        "print_host_webui",
        "printhost_user",
        "printhost_password",
        "printhost_apikey",
        "printhost_cafile",
        "printhost_port",
    ):
        if settings.get(key) not in (None, "", [], [""]):
            raise ValueError("Remove printer connection details from every profile")


def read_preset(kind: Kind, data: bytes, *, allow_templates: bool = False) -> dict:
    preset = json_object(data, f"{kind} profile")
    if preset.get("type") != kind:
        raise ValueError(f"Expected a {kind} profile")
    _name(preset.get("name"), f"{kind} profile name")
    if (not allow_templates and preset.get("include")) or preset.get("inherits_group"):
        raise ValueError(
            "Resolve includes and project inheritance before approving profiles"
        )
    if "post_process" in preset and preset["post_process"] not in ([], ""):
        raise ValueError(f"Remove post_process from the {kind} profile")
    if preset.get("compatible_printers_condition") or preset.get(
        "compatible_prints_condition"
    ):
        raise ValueError(f"Unsupported compatibility condition in {kind} profile")
    reject_connections(preset)
    for key, value in preset.items():
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,128}", key) or not (
            isinstance(value, str)
            or isinstance(value, list)
            and all(isinstance(s, str) for s in value)
        ):
            raise ValueError(f"Invalid native {kind} setting")
        if not value or value == [""]:
            continue
        if key.endswith("_plugin_config_overrides") or key in {
            "bed_custom_model",
            "bed_custom_texture",
            "template_custom_gcode",
            "gcode_substitutions",
        }:
            raise ValueError("Remove untrusted profile paths, custom code or plugins")
        if key.endswith("_gcode") and kind is Kind.PROCESS:
            raise ValueError("Custom process G-code is unsupported")
    return preset


def _resolve(directory: Path, kind: Kind) -> tuple[dict, list[str]]:
    records = []
    identities = []
    seen = set()
    path = directory / f"{kind}.json"
    expected = None
    for level in range(MAX_LEVELS):
        data = read_regular(path, MIB)
        preset = read_preset(kind, data)
        name = preset["name"]
        if name in seen or expected is not None and name != expected:
            raise ValueError(f"Invalid {kind} inheritance chain")
        records.append(preset)
        identities.append(hashlib.sha256(data).hexdigest())
        seen.add(name)
        expected = preset.get("inherits")
        if expected is None or expected == "":
            break
        path = directory / "parents" / f"{kind}-{level + 1}.json"
        if (
            not isinstance(expected, str)
            or expected in seen
            or not path.is_file()
            or path.parent.is_symlink()
        ):
            raise ValueError(f"Missing or cyclic {kind} inheritance")
    else:
        raise ValueError(f"Too many levels of {kind} inheritance")
    merged = {}
    for record in reversed(records):
        merged.update(record)
    merged["inherits"] = ""
    return merged, identities


def _positive(value: object, field: str) -> float:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,9})?", value):
        number = float(value)
        if number > 0:
            return number
    raise ValueError(f"Expected a positive finite {field}")


def _one_number(preset: dict, key: str) -> float:
    numbers = preset.get(key)
    if not isinstance(numbers, list) or len(numbers) != 1:
        raise ValueError(f"Expected one {key}")
    return _positive(numbers[0], key)


def _rectangle(raw: object) -> Rectangle:
    try:
        if not isinstance(raw, list) or len(raw) != 4:
            raise ValueError
        points = [tuple(map(float, p.split("x"))) for p in raw]
        xs, ys = zip(*points, strict=True)
        corners = {(x, y) for x in xs for y in ys}
        if (
            len(corners) != 4
            or set(points) != corners
            or not all(math.isfinite(n) and abs(n) <= 2000 for n in (*xs, *ys))
        ):
            raise ValueError
        if any(
            (a == c) == (b == d)
            for (a, b), (c, d) in zip(points, points[1:] + points[:1])
        ):
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Expected a rectangular printable area or exclusion") from exc
    return Rectangle(min(xs), min(ys), max(xs), max(ys))


def _excluded_volumes(volumes: object) -> tuple[Exclusion, ...]:
    if not isinstance(volumes, str) or len(volumes) > 16384 or volumes.count("|") >= 32:
        raise ValueError("Invalid 3D bed exclusion")
    bounds = []
    try:
        for volume in volumes.split("|"):
            span, polygon = volume.split(";")
            low, high = map(float, span.split(".."))
            points = [tuple(map(float, p.split("x"))) for p in polygon.split(",")]
            xs, ys = zip(*points, strict=True)
            if (
                not 0 <= low < high <= 2000
                or len(points) < 3
                or not all(math.isfinite(n) and abs(n) <= 2000 for n in (*xs, *ys))
                or max(xs) <= min(xs)
                or max(ys) <= min(ys)
            ):
                raise ValueError
            bounds.append(Exclusion(min(xs), min(ys), max(xs), max(ys), low, high))
    except ValueError as exc:
        raise ValueError("Invalid 3D bed exclusion") from exc
    return tuple(bounds)


def _offset(machine: dict) -> tuple[float, float]:
    raw = machine.get("extruder_offset")
    try:
        if not isinstance(raw, list) or len(raw) != 1:
            raise ValueError
        x, y = map(float, raw[0].split("x"))
        if not all(math.isfinite(part) and abs(part) <= 100 for part in (x, y)):
            raise ValueError
    except (AttributeError, ValueError) as exc:
        raise ValueError("Expected one finite nozzle offset") from exc
    return x, y


def _build_volume(machine: dict) -> Bed:
    bounds = _rectangle(machine.get("printable_area"))
    height = _positive(machine.get("printable_height"), "printable height")
    excluded = machine.get("bed_exclude_area", [])
    if not isinstance(excluded, list) or len(excluded) > 64 or len(excluded) % 4:
        raise ValueError("Expected up to sixteen rectangular bed exclusions")
    if machine.get("extruder_printable_area") or any(
        machine.get("extruder_bed_exclude_volumes", [])
    ):
        raise ValueError("Unsupported extruder-specific bed exclusion")
    exclusions = []
    for i in range(0, len(excluded), 4):
        r = _rectangle(excluded[i : i + 4])
        exclusions.append(Exclusion(r.left, r.front, r.right, r.back, 0, height))
    if machine.get("bed_exclude_volumes"):
        exclusions.extend(_excluded_volumes(machine["bed_exclude_volumes"]))
    return Bed(bounds, height, tuple(exclusions), _offset(machine))


def bed_temperature_keys(process: dict) -> tuple[str, str]:
    surface = process.get("curr_bed_type", "Cool Plate")
    if not isinstance(surface, str) or surface not in BUILD_SURFACES:
        raise ValueError("Check the selected build surface")
    key = BUILD_SURFACES[surface]
    return key, key + "_initial_layer"


def _layer_heights(machine: dict, process: dict) -> list[float]:
    minimum = _one_number(machine, "min_layer_height")
    maximum = _one_number(machine, "max_layer_height")
    nozzle = _one_number(machine, "nozzle_diameter")
    initial = _positive(
        process.get("initial_layer_print_height"), "initial_layer_print_height"
    )
    heights = [height for height in LAYER_HEIGHTS_MM if minimum <= height <= maximum]
    if (
        not minimum <= initial <= maximum < nozzle
        or _positive(process.get("layer_height"), "layer_height") not in heights
    ):
        raise ValueError("Selected layer height is incompatible with this nozzle")
    return heights


def _validate_pairing(
    machine: dict, process: dict, filament: dict, *, slots: int = 1
) -> None:
    for preset in (process, filament):
        compatible = preset.get("compatible_printers")
        if not isinstance(compatible, list) or machine["name"] not in compatible:
            raise ValueError(
                f"{preset['type']} profile incompatible with selected printer"
            )
    processes = filament.get("compatible_prints", [])
    if not isinstance(processes, list) or (
        processes and process["name"] not in processes
    ):
        raise ValueError("Filament incompatible with selected process")
    _name(machine.get("printer_model"), "printer model")
    nozzle = _one_number(machine, "nozzle_diameter")
    if nozzle != _positive(
        machine.get("printer_variant"), "nozzle variant"
    ) or nozzle not in (0.4, 0.6):
        raise ValueError("Expected one matching 0.4 mm or 0.6 mm nozzle")
    if (
        machine.get("gcode_flavor") not in ("marlin", "klipper")
        or process.get("print_sequence") != "by layer"
    ):
        raise ValueError("Only Marlin or Klipper printing by layer is supported")
    if (
        filament.get("filament_type") not in (["PLA"], ["PETG"])
        or _one_number(filament, "filament_diameter") != 1.75
    ):
        raise ValueError("Expected a single PLA or PETG filament with 1.75 mm diameter")
    for key in (
        *SUPPORT_SELECTORS,
        "sparse_infill_filament",
        "wall_filament",
        "solid_infill_filament",
        "wipe_tower_filament",
    ):
        allowed = range(slots + 1) if key in SUPPORT_SELECTORS else range(2)
        if key in process and process[key] not in tuple(map(str, allowed)):
            raise ValueError("The process requires another filament slot")
    low = _one_number(filament, "nozzle_temperature_range_low")
    high = _one_number(filament, "nozzle_temperature_range_high")
    for key in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
        values = filament.get(key)
        if (
            not isinstance(values, list)
            or not values
            or not all(low <= _positive(value, key) <= high <= 300 for value in values)
        ):
            raise ValueError("Nozzle temperature outside approved filament range")
    for key in bed_temperature_keys(process):
        if _one_number(filament, key) > 120:
            raise ValueError("Bed temperature outside the approved range")
    distance = process.get("skirt_distance")
    if not isinstance(distance, str) or not re.fullmatch(
        r"[0-9]{1,3}(?:\.[0-9]{1,9})?", distance
    ):
        raise ValueError("Invalid skirt distance in the process profile")
    _layer_heights(machine, process)


@dataclass(frozen=True)
class Profile:
    machine: dict
    process: dict
    filament: dict
    bed: Bed
    parents: dict[str, list[str]]
    sha256: str
    expert_keys: frozenset[str] = frozenset()

    def palette_settings(self) -> dict:
        keys = (
            "filament_type",
            "filament_diameter",
            "nozzle_temperature",
            "nozzle_temperature_initial_layer",
            *bed_temperature_keys(self.process),
            "filament_start_gcode",
            "filament_end_gcode",
            "filament_retraction_length",
            "filament_retract_length_toolchange",
            "filament_retract_restart_extra_toolchange",
        )
        return {
            "machine": self.machine,
            "process": self.process,
            "filament": {key: self.filament.get(key) for key in keys},
        }

    def describe(self, profile_id: str) -> dict:
        multicolor = supports_multicolor(self)
        record = {
            "id": profile_id,
            "sha256": self.sha256,
            "machine": self.machine["name"],
            "machine_model": self.machine["printer_model"],
            "process": self.process["name"],
            "filament": self.filament["name"],
            "nozzle_mm": float(self.machine["nozzle_diameter"][0]),
            "material": self.filament["filament_type"][0],
            "filament_diameter_mm": float(self.filament["filament_diameter"][0]),
            "layer_heights_mm": _layer_heights(self.machine, self.process),
            "initial_layer_height_mm": float(
                self.process["initial_layer_print_height"]
            ),
            "bed": self.bed.describe(),
            "skirt_distance_mm": float(self.process["skirt_distance"]),
            "defaults": read_settings(self.process),
            **describe_expert(
                self.machine, self.process, self.filament, multicolor=multicolor
            ),
        }
        if multicolor:
            settings = json.dumps(
                self.palette_settings(), sort_keys=True, separators=(",", ":")
            )
            record.update(
                multicolor=True,
                palette_compatibility_sha256=hashlib.sha256(
                    settings.encode()
                ).hexdigest(),
            )
        return record

    def apply(self, settings: dict, *, slots: int = 1) -> "Profile":
        if type(slots) is not int or not 1 <= slots <= 4:
            raise ValueError("Invalid number of approved filament slots")
        if not isinstance(settings, dict) or not all(
            isinstance(k, str) for k in settings
        ):
            raise ValueError("Expected print settings")
        edits = settings.copy()
        expert = edits.pop("expert", {})
        process = apply_settings(self.process, edits)
        support_slots = slots if supports_multicolor(self) else 0
        process, filament = apply_expert(
            self.machine, process, self.filament, expert, support_slots=support_slots
        )
        _validate_pairing(self.machine, process, filament, slots=slots)
        return replace(
            self,
            process=process,
            filament=filament,
            expert_keys=self.expert_keys.union(expert),
        )


def supports_multicolor(profile: Profile) -> bool:
    machine = profile.machine
    template = machine.get("change_filament_gcode")
    material = profile.filament["filament_type"][0]
    temperature, high, rate = (
        ("220", "240", "21") if material == "PLA" else ("255", "270", "15")
    )
    speeds = profile.filament.get("filament_max_volumetric_speed")
    return (
        machine["printer_model"] == "Bambu Lab X1 Carbon"
        and machine["gcode_flavor"] == "marlin"
        and machine.get("single_extruder_multi_material") == "1"
        and profile.bed.bounds == Rectangle(0, 0, 256, 256)
        and profile.bed.tool_offset == (0, 2)
        and profile.bed.height == 250
        and profile.filament["nozzle_temperature"][0] == temperature
        and profile.filament["nozzle_temperature_range_high"] == [high]
        and isinstance(speeds, list)
        and len(speeds) > 0
        and speeds[0] == rate
        and machine.get("nozzle_volume") == [str(NOZZLE_MM3)] * 2
        and machine.get("retract_length_toolchange") == ["2", "2"]
        and isinstance(template, str)
        and hashlib.sha256(template.encode()).hexdigest()
        == _CHANGE_TEMPLATES.get(machine["printer_variant"])
        and profile.filament.get("filament_long_retractions_when_cut") == ["1", "1"]
        and profile.filament.get("filament_retraction_distances_when_cut")
        == ["18", "18"]
    )


def load_profile(directory: Path) -> Profile:
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Expected a local profile directory")
    records = {}
    identities = {}
    for kind in Kind:
        records[kind], identities[kind] = _resolve(directory, kind)
    _validate_pairing(**records)
    read_settings(records[Kind.PROCESS])
    digest = hashlib.sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()
    return Profile(
        **records,
        bed=_build_volume(records[Kind.MACHINE]),
        parents={str(kind): chain[1:] for kind, chain in identities.items()},
        sha256=digest,
    )
