"""Verify an operator-installed, single-threaded Muon3D runtime before delivery."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.modules.slicing import imports_settings, policy, provider, registry
from app.modules.slicing.imports import SETTING_TYPES
from app.schemas.slicing import (
    BROWSER_ENGINE_ID,
    BedExclusion,
    PrintBed,
    SliceProfile,
    SliceSettings,
    UnavailableSliceEngine,
)

ENGINE_ID = BROWSER_ENGINE_ID
REGISTRATION = UnavailableSliceEngine(id=ENGINE_ID, label="Muon3D", execution="browser")
_BINARY = "engine-st.wasm"
_PRESETS = {"bbl-x1c-0.4.json", "muon3d-m1-0.4.json"}
PINNED_DIGESTS = MappingProxyType(
    {
        "host-chunk.2eb1edc7a29e6cf5.js": "2eb1edc7a29e6cf5c3832185f36424796f4be2187ff8219161ee245b52dcfb25",
        "host.0f3228fe296b95e5.js": "0f3228fe296b95e5d000023126285933d5b2c1ece7a8e74d8e22e453ba617b4c",
        "engine-st.wasm": "290e5825b14a0e9cbed453304af32644c2f1e269e413cf0bf37d7efc5c1ab6ea",
        "engine-st.mjs": "46602f1e095e45ddd8a96667486d0f4210dd967752e383e36207187474c5f53d",
        "manifest.json": "9e7b830a1101a30fb59c08fc3eceda7516de3d903c69dfe46e18f0fe213a95c4",
        "bbl-x1c-0.4.json": "fa7f793722bfa66273ddfee1f86d655c1f49c0e22dc3e933a8e3d7f5770bc99a",
        "muon3d-m1-0.4.json": "532715b19332f374bf4b2b1d78b41156cba9ddaca073f68b784dde0cc3519a96",
    }
)


def enabled() -> bool:
    return (
        bool(settings.slicing_browser_runtime)
        and ENGINE_ID not in policy.read().disabled
    )


def catalog() -> provider.Catalog:
    return _verified()[0]


def read_asset(name: str) -> tuple[bytes, str]:
    if name not in PINNED_DIGESTS:
        raise OperationError("slicing_unavailable", kind=ErrorKind.NOT_FOUND)
    _, content = _verified(name)
    if content is None:
        raise OperationError("slicing_unavailable", kind=ErrorKind.NOT_FOUND)
    if name == _BINARY:
        return content, "application/wasm"
    if name.endswith(".json"):
        return content, "application/json"
    return content, "application/javascript"


@contextmanager
def _directory(root: Path) -> Generator[int]:
    if not root.is_absolute() or ".." in root.parts or len(root.parts) < 2:
        raise ValueError("Expected an absolute local runtime directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root.anchor, flags)
    try:
        for component in root.parts[1:]:
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def _read(directory: int, name: str) -> bytes | None:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        if name in _PRESETS:
            return None
        raise
    limit = 12 * 1024**2 if name == _BINARY else 128 * 1024
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise ValueError("Expected a bounded runtime file")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError("Runtime file changed")
        data = stream.read(info.st_size + 1)
    if (
        len(data) != info.st_size
        or hashlib.sha256(data).hexdigest() != PINNED_DIGESTS[name]
    ):
        raise ValueError("Unexpected runtime bytes")
    return data


def _verified(requested: str | None = None) -> tuple[provider.Catalog, bytes | None]:
    root = settings.slicing_browser_runtime
    if not root or ENGINE_ID in policy.read().disabled:
        raise OperationError("slicing_unavailable", kind=ErrorKind.NOT_FOUND)
    try:
        digests = {}
        profiles = []
        content = None
        with _directory(Path(root)) as directory:
            for name in sorted(PINNED_DIGESTS):
                data = _read(directory, name)
                if data is None:
                    continue
                digests[name] = PINNED_DIGESTS[name]
                if name in _PRESETS:
                    profiles.append(_profile(name, data))
                if name == requested:
                    content = data
        binding = registry.Binding(
            **REGISTRATION.model_dump(),
            provider_sha256=hashlib.sha256(
                json.dumps(digests, sort_keys=True).encode()
            ).hexdigest(),
        )
        installation = provider.Catalog(
            binding=binding,
            engine=binding.label,
            version="0.6.0-m1.9",
            binary_sha256=PINNED_DIGESTS[_BINARY],
            profiles=tuple(profiles),
        )
        return installation, content
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise OperationError(
            "slicing_browser_invalid", kind=ErrorKind.UNAVAILABLE
        ) from exc


def _point(raw: str) -> tuple[float, float]:
    x, y = map(float, raw.split("x"))
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("Invalid bed coordinate")
    return x, y


def _extent(points: list[str]) -> tuple[float, float, float, float]:
    x, y = zip(*map(_point, points), strict=True)
    return min(x), min(y), max(x), max(y)


def _bed(machine: dict) -> PrintBed:
    left, front, width, depth = _extent(machine["printable_area"])
    if left != 0 or front != 0:
        raise ValueError("Unexpected printable origin")
    dx, dy = _point(machine["extruder_offset"][0])
    zones = []
    if machine["bed_exclude_area"]:
        zones.append(machine["bed_exclude_area"])
    for volume in machine["bed_exclude_volumes"].split("|"):
        if volume:
            zones.append(volume.split(";")[1].split(","))
    exclusions = []
    for zone in zones:
        x1, y1, x2, y2 = _extent(zone)
        exclusions.append(
            BedExclusion(
                left=round(x1 - width / 2, 5),
                front=round(y1 - depth / 2, 5),
                right=round(x2 - width / 2, 5),
                back=round(y2 - depth / 2, 5),
            )
        )
    return PrintBed(
        width=width,
        depth=depth,
        height=float(machine["printable_height"]),
        origin_x=-dx,
        origin_y=-dy,
        exclusions=tuple(exclusions),
    )


def _profile(name: str, data: bytes) -> SliceProfile:
    preset = json.loads(data)
    machine = preset["machine"]
    (filament,) = preset["filaments"]
    process = preset["process"]
    controls = {}
    for key in SETTING_TYPES:
        value = process[key]
        if isinstance(value, list):
            if len(set(value)) != 1:
                raise ValueError("Ambiguous process default")
            value = value[0]
        controls[key] = value
    defaults = imports_settings.settings(controls, set())
    return SliceProfile(
        id=Path(name).stem,
        sha256=PINNED_DIGESTS[name],
        machine=machine["name"],
        machine_model=machine["printer_model"],
        nozzle_mm=float(machine["nozzle_diameter"][0]),
        initial_layer_height_mm=float(process["initial_layer_print_height"]),
        filament=filament["name"],
        filament_diameter_mm=float(filament["filament_diameter"][0]),
        material=filament["filament_type"][0],
        process=process["name"],
        bed=_bed(machine),
        skirt_distance_mm=float(process["skirt_distance"]),
        defaults=SliceSettings.model_validate(defaults),
    )
