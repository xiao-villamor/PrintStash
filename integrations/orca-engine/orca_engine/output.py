"""Verify one completed sandbox volume before publishing any result bytes."""

import json
import math
import os
import shutil
from pathlib import Path

from . import GENERATOR, gcode
from .errors import Code, Refusal
from .expert import verify_expert
from .files import MAX_GCODE, MAX_SNAPSHOT, MIB, json_object, regular
from .palette import Palette, flush_settings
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


def _check_result(
    result: dict, profile: Profile, project_triangles: int | None = None
) -> None:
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
    if project_triangles is not None and plate["triangle_count"] != project_triangles:
        raise Refusal(
            Code.INVALID_SOURCE,
            "OrcaSlicer changed the project triangle count. Repair the mesh before painting.",
        )
    requested = read_settings(profile.process)
    for key in ("layer_height", "wall_loops", "sparse_infill_density"):
        if not math.isclose(
            _number(result.get(key)), float(requested[key]), abs_tol=1e-6
        ):
            raise ValueError("OrcaSlicer did not use the requested settings")


def _verify_material(material: dict, filament: dict, *, multi: bool) -> None:
    area = math.pi * (float(filament["filament_diameter"][0]) / 2) ** 2
    length = _number(material.get("length"))
    volume = _number(material.get("volume"))
    weight = _number(material.get("weight"))
    cost = _number(material.get("cost"))
    if (
        not length
        or not volume
        or not weight
        or not math.isclose(volume / area, length, abs_tol=0.01, rel_tol=1e-6)
    ):
        raise ValueError("Inconsistent material statistics")
    if multi:
        purge = material.get("flush")
        if not isinstance(purge, dict) or _number(purge.get("volume")) > volume:
            raise ValueError("Invalid purge volume")
    for key, quantity, observed, tolerance in (
        ("filament_density", volume, weight, 0.00006),
        ("filament_cost", weight, cost, 0.0051),
    ):
        if key not in filament:
            continue
        values = filament[key]
        if (
            not isinstance(values, list)
            or len(values) != 1
            or not math.isclose(
                float(values[0]) * quantity / 1000,
                observed,
                abs_tol=tolerance,
                rel_tol=1e-6,
            )
        ):
            raise ValueError(
                "Material cost or density differs from the approved filament"
            )


def _materials(summary: dict, profile: Profile, palette: Palette) -> list[dict]:
    count = len(palette) or 1
    materials = summary.get("filaments")
    changes = summary.get("filament_changes")
    if (
        not isinstance(materials, list)
        or not 1 <= len(materials) <= count
        or type(changes) is not int
        or not len(materials) - 1 <= changes <= count * summary["layer_count"]
        or (len(materials) == 1 and changes != 0)
    ):
        raise ValueError("Unexpected number of filaments or tool changes")
    by_slot: dict[int, dict] = {}
    for material in materials:
        if (
            not isinstance(material, dict)
            or type(material.get("id")) is not int
            or not 1 <= material["id"] <= count
            or material["id"] in by_slot
        ):
            raise ValueError("Unknown or duplicate filament slot")
        number = material["id"]
        approved = palette[number - 1].profile if palette else profile
        _verify_material(material, approved.filament, multi=count > 1)
        by_slot[number] = material
    for part, total, step in (
        ("volume", "volume", 0.001),
        ("weight", "weight", 0.0001),
        ("cost", "filament_cost", 0.01),
    ):
        tolerance = 0 if len(materials) == 1 else step * (len(materials) + 1) / 2 + 1e-9
        if (
            abs(sum(m[part] for m in materials) - _number(summary.get(total)))
            > tolerance
        ):
            raise ValueError("Inconsistent material totals")
    return [
        by_slot.get(
            index,
            {
                "id": index,
                "length": 0.0,
                "weight": 0.0,
                "volume": 0.0,
                "cost": 0.0,
                "flush": {"volume": 0.0},
            },
        )
        for index in range(1, count + 1)
    ]


def _layer_heights(details: list, profile: Profile) -> tuple[tuple[float, ...], bool]:
    heights: list[float] = []
    final_travel = False
    for index, layer in enumerate(details):
        if not isinstance(layer, dict) or "z" not in layer:
            raise ValueError("Invalid layer statistics")
        height = _number(layer["z"])
        duration = _number(layer.get("time"))
        weight = _number(layer.get("weight"))
        previous = heights[-1] if heights else 0.0
        if (
            height == 0
            and previous > 0
            and index == len(details) - 1
            and weight == 0
            and _number(layer.get("volume")) == 0
            and layer.get("features") == {}
            and 0 < _number(layer.get("travel_time")) <= duration
        ):
            height = previous + float(profile.process["layer_height"])
            final_travel = True
        if not previous < height <= profile.bed.height:
            raise ValueError("Layer beyond printable height or out of sequence")
        heights.append(height)
    return tuple(heights), final_travel


def _metrics(
    stats: dict, count: int, profile: Profile, *, palette: Palette = ()
) -> dict:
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
    heights, final_travel = _layer_heights(details, profile)
    materials = _materials(summary, profile, palette)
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
    return summary | {
        "filaments": materials,
        "layer_z": heights,
        "travel_only_last_layer": final_travel,
    }


def _snapshot(effective: dict, profile: Profile, palette: Palette = ()) -> bytes:
    reject_connections(effective)
    machine, process, filament = profile.machine, profile.process, profile.filament
    filaments = [slot.profile.filament for slot in palette] or [filament]
    expected = {
        "printer_settings_id": machine["name"],
        "filament_settings_id": [f["name"] for f in filaments],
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
            k: [v for f in filaments for v in f[k]]
            for k in (
                "filament_diameter",
                "filament_type",
                "nozzle_temperature",
                "nozzle_temperature_initial_layer",
                *bed_temperature_keys(process),
            )
        },
    }
    if palette:
        expected["filament_colour"] = [slot.color for slot in palette]
        for key in ("filament_density", "filament_cost"):
            if all(key in f for f in filaments):
                expected[key] = [v for f in filaments for v in f[key]]
    if len(palette) > 1:
        expected.update(flush_settings(len(palette)))
        expected["nozzle_volume"] = machine["nozzle_volume"]
    verify_expert(effective, process, filament, profile.expert_keys, len(filaments))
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
            **({"filaments": [slot.snapshot() for slot in palette]} if palette else {}),
        },
        allow_nan=False,
    ).encode()
    if len(data) > MAX_SNAPSHOT:
        raise ValueError("Settings snapshot exceeds the size limit")
    return data


def validate_output(
    directory: int,
    profile: Profile,
    count: int,
    staging: Path,
    *,
    palette: Palette = (),
    project_triangles: int | None = None,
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
        _check_result(_json(directory, _RESULT), profile, project_triangles)
        snapshot = _snapshot(_json(directory, _EFFECTIVE), profile, palette)
        summary = _metrics(
            _json(directory, _STATS, 8 * MIB), count, profile, palette=palette
        )
        with regular(_GCODE, MAX_GCODE, directory=directory, output=True) as stream:
            checksum = gcode.digest(
                stream,
                summary,
                profile.machine["gcode_flavor"],
                profile.bed,
                startup=Startup(profile),
                palette=palette,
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
        **(
            {"warnings": ["travel_only_last_layer"]}
            if summary["travel_only_last_layer"]
            else {}
        ),
        **(
            {"filament_grams": [f["weight"] for f in summary["filaments"]]}
            if palette
            else {}
        ),
    }
