"""Verify one completed sandbox volume before publishing any result bytes."""

import json
import math
import os
import shutil
from pathlib import Path

from . import GENERATOR, gcode
from .errors import Code, Refusal
from .files import MAX_GCODE, MAX_SNAPSHOT, MIB, json_object, regular
from .profiles import Profile, bed_temperature_keys, reject_connections
from .settings import read_settings
from .startup import Startup

_RESULT = "result.json"
_STATS = "plate_1.statistics.json"
_GCODE = "plate_1.gcode"
_EFFECTIVE = "effective.json"


def _json(directory: int, name: str, limit: int = MIB) -> dict:
    with regular(name, limit, directory=directory, output=True) as stream:
        return json_object(stream.read(), name)


def engine_failure(directory: int) -> Refusal:
    fallback = Refusal(
        Code.FAILED,
        "OrcaSlicer refused the plate or exceeded its limits. Check the mesh and profiles.",
    )
    try:
        result = _json(directory, _RESULT)
    except (ValueError, OSError):
        return fallback
    code = result.get("return_code")
    if code == -6:
        return Refusal(
            Code.INVALID_SOURCE, "OrcaSlicer could not read the staged geometry"
        )
    if code in (-61, -17):
        return Refusal(
            Code.INCOMPATIBLE,
            "Check the printer, build plate, filament and process combination",
        )
    warnings = result.get("warnings")
    if (
        code == -100
        and isinstance(warnings, list)
        and warnings
        and all(
            isinstance(warning, dict)
            and warning.get("class") == "slicing_warning_non_critical"
            and warning.get("plate_id") == 1
            and isinstance(warning.get("text"), str)
            and "has floating regions" in warning["text"]
            and "enable support generation" in warning["text"]
            for warning in warnings
        )
    ):
        return Refusal(
            Code.NEEDS_SUPPORT,
            "Floating regions detected. Reorient the object or enable supports.",
        )
    return fallback


def _number(value: object) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("Invalid numeric slicing statistic")
    return float(value)


def _check_result(result: dict, profile: Profile) -> None:
    code = result.get("return_code")
    if type(code) is not int or code != 0:
        raise ValueError("OrcaSlicer did not complete successfully")
    if result.get("strict_mode") is not True or result.get("warnings") != []:
        raise ValueError("Expected a strict slice without warnings")
    plates = result.get("sliced_plates")
    if (
        not isinstance(plates, list)
        or len(plates) != 1
        or not isinstance(plates[0], dict)
    ):
        raise ValueError("Expected one sliced plate")
    plate = plates[0]
    if (
        type(plate.get("id")) is not int
        or plate["id"] != 1
        or plate.get("warning_message") != ""
        or type(plate.get("triangle_count")) is not int
        or plate["triangle_count"] <= 0
    ):
        raise ValueError("Missing or invalid first plate")
    requested = read_settings(profile.process)
    for key in ("layer_height", "wall_loops", "sparse_infill_density"):
        if not math.isclose(
            _number(result.get(key)), float(requested[key]), abs_tol=1e-6
        ):
            raise ValueError("OrcaSlicer did not use the requested settings")


def _metrics(stats: dict, count: int, profile: Profile) -> dict:
    if (
        stats.get("generator") != GENERATOR
        or type(stats.get("version")) is not int
        or stats["version"] != 1
        or stats.get("units")
        != {"time": "s", "weight": "g", "length": "mm", "volume": "mm3"}
    ):
        raise ValueError("Unsupported OrcaSlicer statistics format")
    summary = stats.get("summary")
    if not isinstance(summary, dict) or not summary:
        raise ValueError("Missing slicing summary")
    if (
        not 0 < _number(summary.get("time")) <= 60_000_000
        or not 0 < _number(summary.get("weight")) <= 1_000_000
    ):
        raise ValueError("Invalid print duration or weight")
    layers = summary.get("layer_count")
    details = stats.get("layers")
    if (
        type(layers) is not int
        or not 1 <= layers <= 1_000_000
        or not isinstance(details, list)
        or len(details) != layers
    ):
        raise ValueError("Inconsistent layer statistics")
    previous = 0.0
    for layer in details:
        if (
            not isinstance(layer, dict)
            or not previous < _number(layer.get("z")) <= profile.bed.height
        ):
            raise ValueError("Layer beyond printable height or out of sequence")
        previous = layer["z"]
        _number(layer.get("time"))
        _number(layer.get("weight"))
    materials = summary.get("filaments")
    if (
        not isinstance(materials, list)
        or len(materials) != 1
        or not isinstance(materials[0], dict)
        or type(materials[0].get("id")) is not int
        or materials[0]["id"] != 1
        or type(summary.get("filament_changes")) is not int
        or summary["filament_changes"] != 0
    ):
        raise ValueError("Expected a single filament")
    material = materials[0]
    area = math.pi * (float(profile.filament["filament_diameter"][0]) / 2) ** 2
    if (
        not _number(material.get("length"))
        or not _number(material.get("volume"))
        or _number(material.get("volume")) != _number(summary.get("volume"))
        or not math.isclose(
            material["volume"] / area, material["length"], abs_tol=0.01, rel_tol=1e-6
        )
        or _number(material.get("weight")) != summary["weight"]
        or _number(material.get("cost")) != _number(summary.get("filament_cost"))
    ):
        raise ValueError("Inconsistent material statistics")
    objects = stats.get("objects")
    if not isinstance(objects, list) or len(objects) != count:
        raise ValueError("Inconsistent object count")
    names = {f"object-{i}.stl" for i in range(count)}
    for entry in objects:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or entry["name"] not in names
            or type(entry.get("instance")) is not int
            or entry["instance"] != 0
            or not _number(entry.get("weight"))
        ):
            raise ValueError("Missing or unexpected object")
        names.remove(entry["name"])
    return summary


def _snapshot(effective: dict, profile: Profile) -> bytes:
    reject_connections(effective)
    machine, process, filament = profile.machine, profile.process, profile.filament
    expected = {
        "printer_settings_id": machine["name"],
        "filament_settings_id": [filament["name"]],
        "print_settings_id": process["name"],
        "initial_layer_print_height": process["initial_layer_print_height"],
        "post_process": [],
        "curr_bed_type": process.get("curr_bed_type", "Cool Plate"),
        **{
            k: machine[k]
            for k in (
                "printer_model",
                "gcode_flavor",
                "nozzle_diameter",
                "extruder_offset",
                "printable_area",
                "printable_height",
            )
        },
        **{
            k: filament[k]
            for k in (
                "filament_diameter",
                "filament_type",
                "nozzle_temperature",
                "nozzle_temperature_initial_layer",
                *bed_temperature_keys(process),
            )
        },
    }
    if any(effective.get(k) != v for k, v in expected.items()) or read_settings(
        effective
    ) != read_settings(process):
        raise ValueError("The effective settings differ from the approved request")
    data = json.dumps(
        {
            "machine": machine,
            "process": process,
            "filament": filament,
            "parents": profile.parents,
            "effective": effective,
        },
        allow_nan=False,
    ).encode()
    if len(data) > MAX_SNAPSHOT:
        raise ValueError("Settings snapshot exceeds the size limit")
    return data


def validate_output(
    directory: int, profile: Profile, count: int, staging: Path
) -> dict:
    try:
        remaining = {_RESULT, _STATS, _GCODE, _EFFECTIVE}
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name not in remaining:
                    raise ValueError("Unexpected OrcaSlicer output")
                remaining.remove(entry.name)
        if remaining:
            raise ValueError("Incomplete OrcaSlicer output")
        _check_result(_json(directory, _RESULT), profile)
        snapshot = _snapshot(_json(directory, _EFFECTIVE), profile)
        summary = _metrics(_json(directory, _STATS, 8 * MIB), count, profile)
        with regular(_GCODE, MAX_GCODE, directory=directory, output=True) as stream:
            checksum = gcode.digest(
                stream,
                summary,
                profile.machine["gcode_flavor"],
                profile.bed,
                startup=Startup(profile),
            )
            stream.seek(0)
            with (staging / "result.gcode").open("xb") as target:
                shutil.copyfileobj(stream, target, MIB)
        with (staging / "settings.json").open("xb") as target:
            target.write(snapshot)
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        raise Refusal(
            Code.FAILED,
            "Could not verify the generated G-code, settings and statistics",
        ) from exc
    return {
        "profile_sha256": profile.sha256,
        "seconds": summary["time"],
        "grams": summary["weight"],
        "filament_cost": summary["filament_cost"],
        "layers": summary["layer_count"],
        "sha256": checksum,
    }
