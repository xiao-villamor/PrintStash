"""Verify source identity, transform STL triangles and stage one private plate."""

import hashlib
import io
import json
import math
import re
import struct
from array import array
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from .errors import Code, Refusal
from .files import MAX_PLATE, MAX_SOURCE, read_regular
from .options import OPTION_KEYS, Options, parse_options
from .palette import Palette
from .profiles import Profile, Rectangle
from .project import Project, project_writer

_MAX_TRIANGLES = 2_000_000
_FACET = struct.Struct("<12f2x")
_HEADER_SIZE = 84
_NUMBER = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_EPSILON = 0.00001


def _lines(data: bytes) -> Iterator[list[bytes]]:
    stream = io.BytesIO(data)
    while raw := stream.readline(1025):
        if len(raw) > 1024 or not raw.isascii() or b"\0" in raw:
            raise ValueError("Invalid ASCII STL line")
        parts = raw.split()
        if parts:
            yield parts


def _triple(line: list[bytes], prefix: list[bytes]) -> list[float]:
    if (
        len(line) != len(prefix) + 3
        or line[:-3] != prefix
        or not all(_NUMBER.fullmatch(n) for n in line[-3:])
    ):
        raise ValueError("Expected three ASCII STL coordinates")
    values = [float(n) for n in line[-3:]]
    if not all(math.isfinite(n) and abs(n) <= 1e7 for n in values):
        raise ValueError("Invalid STL coordinates")
    return values


def _ascii_mesh(data: bytes) -> bytes:
    lines = _lines(data)
    facets = bytearray(_HEADER_SIZE)
    try:
        if next(lines)[0] != b"solid":
            raise ValueError("Expected a complete STL in millimetres")
        while (line := next(lines))[0] != b"endsolid":
            if len(facets) >= _HEADER_SIZE + _MAX_TRIANGLES * _FACET.size:
                raise ValueError("Too many STL triangles")
            values = _triple(line, [b"facet", b"normal"])
            if next(lines) != [b"outer", b"loop"]:
                raise ValueError("Invalid ASCII STL facet")
            for _ in range(3):
                values.extend(_triple(next(lines), [b"vertex"]))
            if next(lines) != [b"endloop"] or next(lines) != [b"endfacet"]:
                raise ValueError("Incomplete ASCII STL facet")
            facets.extend(_FACET.pack(*values))
    except StopIteration as exc:
        raise ValueError("Incomplete ASCII STL") from exc
    if next(lines, None) is not None:
        raise ValueError("Unexpected content after the STL solid")
    struct.pack_into("<I", facets, 80, (len(facets) - _HEADER_SIZE) // _FACET.size)
    return bytes(facets)


def _mesh(path: Path, expected: str, budget: int) -> tuple[bytes, int]:
    data = read_regular(path, min(MAX_SOURCE, budget))
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Source STL changed. Reload the exact Design Version.")
    if len(data) >= _HEADER_SIZE:
        count = struct.unpack_from("<I", data, 80)[0]
        if (
            1 <= count <= _MAX_TRIANGLES
            and len(data) == _HEADER_SIZE + count * _FACET.size
        ):
            header = data[:80].upper()
            attributes = _HEADER_SIZE + _FACET.size - 2
            if (
                b"COLOR=" in header
                or b"MATERIAL=" in header
                or any(data[attributes :: _FACET.size])
                or any(data[attributes + 1 :: _FACET.size])
            ):
                raise Refusal(
                    Code.UNSUPPORTED_COLOR,
                    "This binary STL includes color, material or facet attributes. Export a plain single-material STL.",
                )
            return data, len(data)
    if data[:1024].lstrip().startswith(b"solid"):
        converted = _ascii_mesh(data)
        if len(converted) > _HEADER_SIZE:
            return converted, len(data)
    raise ValueError(
        "Expected a complete binary or ASCII STL with 1 to 2,000,000 triangles"
    )


def _check_volume(data: bytes) -> None:
    plane = None
    for facet in _FACET.iter_unpack(memoryview(data)[_HEADER_SIZE:]):
        if plane is None:
            x, y, z, bx, by, bz, cx, cy, cz = facet[3:]
            u, v, w = bx - x, by - y, bz - z
            a, b, c = cx - x, cy - y, cz - z
            normal = (v * c - w * b, w * a - u * c, u * b - v * a)
            length = math.hypot(*normal)
            if length:
                plane = (*normal, x, y, z, length * 1e-6)
            continue
        nx, ny, nz, x, y, z, tolerance = plane
        for i in (3, 6, 9):
            if (
                abs(
                    nx * (facet[i] - x)
                    + ny * (facet[i + 1] - y)
                    + nz * (facet[i + 2] - z)
                )
                > tolerance
            ):
                return
    raise Refusal(Code.INVALID_SOURCE, "STL must enclose a three-dimensional shape")


@dataclass(frozen=True)
class Pose:
    source: int
    x: float
    y: float
    rx: float
    ry: float
    rz: float
    scale: float
    options: Options


def _pose(raw: object, profile: Profile, slots: int) -> Pose:
    required = {
        "source",
        "x",
        "y",
        "rx",
        "ry",
        "rz",
        "scale",
    }
    if not isinstance(raw, dict) or set(raw) - OPTION_KEYS != required:
        raise Refusal(
            Code.INVALID_PLATE, "Expected a source, XY position, rotations and scale"
        )
    if type(raw["source"]) is not int:
        raise Refusal(Code.INVALID_PLATE, "Invalid source index")
    for key in ("x", "y", "rx", "ry", "rz", "scale"):
        value = raw[key]
        if type(value) not in (int, float) or not -36000 <= value <= 36000:
            raise Refusal(
                Code.INVALID_PLATE, "Check the position, orientation and scale"
            )
    if max(abs(raw["x"]), abs(raw["y"])) > 1000 or not 0.01 <= raw["scale"] <= 10000:
        raise Refusal(Code.INVALID_PLATE, "Check the position and scale")
    return Pose(
        **{k: raw[k] for k in required}, options=parse_options(raw, profile, slots)
    )


def _rotate(data: bytes, pose: Pose) -> tuple[array, list[float], list[float]]:
    rx, ry, rz = (
        math.radians(math.fmod(angle, 360)) for angle in (pose.rx, pose.ry, pose.rz)
    )
    cx, cy, cz = math.cos(rx), math.cos(ry), math.cos(rz)
    sx, sy, sz = math.sin(rx), math.sin(ry), math.sin(rz)
    factor = pose.scale / 100
    positions = array("f")
    for facet in _FACET.iter_unpack(memoryview(data)[_HEADER_SIZE:]):
        if not all(map(math.isfinite, facet)):
            raise Refusal(
                Code.INVALID_SOURCE, "Expected finite STL coordinates and normals"
            )
        for i in (3, 6, 9):
            a, b, c = facet[i], facet[i + 1], facet[i + 2]
            if max(abs(a), abs(b), abs(c)) > 1e7:
                raise Refusal(
                    Code.INVALID_SOURCE, "Check the STL units. Use millimetres."
                )
            y1, z1 = b * cx - c * sx, b * sx + c * cx
            x2, z2 = a * cy + z1 * sy, z1 * cy - a * sy
            positions.extend(
                (
                    (x2 * cz - y1 * sz) * factor,
                    (x2 * sz + y1 * cz) * factor,
                    z2 * factor,
                )
            )
    lower = [min(positions[i::3]) for i in range(3)]
    upper = [max(positions[i::3]) for i in range(3)]
    if any(maximum <= minimum for minimum, maximum in zip(lower, upper, strict=True)):
        raise Refusal(
            Code.INVALID_SOURCE, "STL must have positive extent along every axis"
        )
    return positions, lower, upper


def _footprint(
    profile: Profile, pose: Pose, size: list[float], placed: list[Rectangle]
) -> Rectangle:
    bed = profile.bed
    limits = bed.bounds
    x = limits.left + limits.width / 2 + pose.x
    y = limits.front + limits.depth / 2 + pose.y
    width, depth, height = size
    if height < float(profile.process["initial_layer_print_height"]) / 2:
        raise Refusal(
            Code.INVALID_PLATE,
            "Too thin for the first layer. Check STL units and scale.",
        )
    bounds = Rectangle(x - width / 2, y - depth / 2, x + width / 2, y + depth / 2)
    brim = (
        float(profile.process["brim_width"])
        if profile.process["brim_type"] in ("outer_only", "auto_brim")
        else 0
    )
    loops = int(float(profile.process["skirt_loops"]))
    skirt = 0
    if loops:
        distance = float(profile.process["skirt_distance"])
        skirt = distance + loops * float(profile.machine["nozzle_diameter"][0]) * 1.5
    margin = brim + skirt
    if (
        bounds.left - margin < limits.left - _EPSILON
        or bounds.front - margin < limits.front - _EPSILON
        or bounds.right + margin > limits.right + _EPSILON
        or bounds.back + margin > limits.back + _EPSILON
        or height > bed.height + _EPSILON
    ):
        raise Refusal(
            Code.INVALID_PLATE,
            "Object, brim or skirt exceeds build volume. Reposition or scale the object.",
        )
    if any(bounds.overlaps(region, margin) for region in bed.exclusions):
        raise Refusal(
            Code.INVALID_PLATE, "Move the object clear of the bed exclusion zone"
        )
    if any(bounds.overlaps(other, max(2, 2 * brim) - _EPSILON) for other in placed):
        raise Refusal(
            Code.INVALID_PLATE,
            "Separate objects by at least 2 mm with room for their brims",
        )
    return bounds


def _write_object(
    path: Path, positions: array, dx: float, dy: float, dz: float
) -> None:
    with path.open("xb") as stream:
        stream.write(struct.pack("<80sI", b"PrintStash", len(positions) // 9))
        for i in range(0, len(positions), 9):
            stream.write(
                _FACET.pack(
                    0,
                    0,
                    0,
                    positions[i] + dx,
                    positions[i + 1] + dy,
                    positions[i + 2] + dz,
                    positions[i + 3] + dx,
                    positions[i + 4] + dy,
                    positions[i + 5] + dz,
                    positions[i + 6] + dx,
                    positions[i + 7] + dy,
                    positions[i + 8] + dz,
                )
            )


def prepare_inputs(
    work: Path,
    hashes: list[str],
    objects: object,
    profile: Profile,
    dest: Path | None,
    palette: Palette = (),
) -> int | None:
    if (
        not isinstance(objects, list)
        or not 1 <= len(objects) <= 16
        or not 1 <= len(hashes) <= 16
    ):
        raise Refusal(
            Code.INVALID_PLATE, "Place between one and sixteen objects on a plate"
        )
    poses = [_pose(raw, profile, len(palette) or 1) for raw in objects]
    if sum(len(p.options.supports) + len(p.options.colors) for p in poses) > 12000:
        raise Refusal(Code.INVALID_PLATE, "Limit each plate to 12,000 paint ranges")
    if {pose.source for pose in poses} != set(range(len(hashes))):
        raise Refusal(
            Code.INVALID_PLATE,
            "Include the library STL and every extra source on your plate",
        )
    if dest is not None:
        if dest.exists() or dest.is_symlink():
            raise Refusal(Code.FAILED, "Staging requires a fresh private directory")
        dest.mkdir(mode=0o700)
    advanced = bool(palette) or any(pose.options.advanced for pose in poses)
    with (
        project_writer(dest / "project.3mf", profile, palette)
        if advanced and dest is not None
        else nullcontext() as project
    ):
        triangles = _stage_objects(work, hashes, poses, profile, dest, project)
    if dest is not None:
        presets = {
            "machine": profile.machine,
            "filament": profile.filament,
            "process": profile.process,
        }
        for index, slot in enumerate(palette[1:], 2):
            presets[f"filament-{index}"] = slot.profile.filament
        for name, value in presets.items():
            (dest / f"{name}.json").write_text(
                json.dumps(value, allow_nan=False), encoding="utf-8"
            )
    return triangles if advanced else None


def _stage_objects(
    work: Path,
    hashes: list[str],
    poses: list[Pose],
    profile: Profile,
    dest: Path | None,
    project: Project | None,
) -> int:
    placed = []
    remaining = _MAX_TRIANGLES
    budget = MAX_PLATE
    for source, expected in enumerate(hashes):
        file = work / ("model.stl" if source == 0 else f"extra-{source}.stl")
        try:
            data, size = _mesh(file, expected, budget)
            budget -= size
        except ValueError as exc:
            raise Refusal(Code.INVALID_SOURCE, str(exc)) from exc
        _check_volume(data)
        for index, pose in enumerate(poses):
            if pose.source != source:
                continue
            remaining -= (len(data) - _HEADER_SIZE) // _FACET.size
            if remaining < 0:
                raise Refusal(
                    Code.INVALID_PLATE, "Limit the whole plate to two million triangles"
                )
            positions, low, high = _rotate(data, pose)
            footprint = _footprint(
                profile, pose, [high[i] - low[i] for i in range(3)], placed
            )
            placed.append(footprint)
            pose.options.check_mesh(footprint, high[2] - low[2], positions, profile.bed)
            if project is not None:
                project.add(index, pose.options, positions, low, footprint)
            elif dest is not None:
                _write_object(
                    dest / f"object-{index}.stl",
                    positions,
                    footprint.left - low[0],
                    footprint.front - low[1],
                    -low[2],
                )
    return _MAX_TRIANGLES - remaining
