"""Prepare native presets for operator review without enabling them or fetching dependencies."""

import json
import shutil
import tempfile
from pathlib import Path

from .files import MIB, read_regular
from .profiles import MAX_LEVELS, Kind, load_profile, read_preset


def _named(source: Path, kind: Kind, name: object, *, template: bool = False) -> dict:
    if (
        not isinstance(name, str)
        or not name.isprintable()
        or not name.strip()
        or len(name) > 160
        or name in (".", "..")
        or "/" in name
        or "\\" in name
    ):
        raise ValueError(f"Expected a local {kind} preset name without a path")
    directory = source / kind
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Expected a local {kind} preset directory")
    data = read_regular(directory / f"{name}.json", MIB)
    preset = read_preset(kind, data, allow_templates=not template)
    if preset["name"] != name:
        raise ValueError(f"Incorrect {kind} preset name")
    if template and (preset.get("inherits") or preset.get("instantiation") != "false"):
        raise ValueError(f"Expected a standalone {kind} template")
    return preset


def _materialize(source: Path, kind: Kind, preset: dict) -> dict:
    includes = preset.pop("include", [])
    if (
        not isinstance(includes, list)
        or len(includes) > 16
        or len(set(includes)) != len(includes)
    ):
        raise ValueError(f"Expected up to sixteen named {kind} templates")
    values = {}
    for name in includes:
        template = _named(source, kind, name, template=True)
        for key, value in template.items():
            if key in {"name", "type", "instantiation", "from", "inherits", "include"}:
                continue
            if key in values and values[key] != value and key not in preset:
                raise ValueError(f"Conflicting {kind} templates")
            values[key] = value
    return values | preset


def _chain(source: Path, target: Path, kind: Kind, name: str, changes: dict) -> None:
    seen = set()
    for level in range(MAX_LEVELS):
        preset = _materialize(source, kind, _named(source, kind, name))
        if name in seen:
            raise ValueError(f"Cyclic {kind} inheritance")
        seen.add(name)
        if level == 0:
            preset.update(changes)
            path = target / f"{kind}.json"
        else:
            path = target / "parents" / f"{kind}-{level}.json"
            path.parent.mkdir(exist_ok=True, mode=0o700)
        data = json.dumps(
            preset, indent=2, ensure_ascii=False, allow_nan=False
        ).encode()
        if len(data) > MIB:
            raise ValueError(f"Materialized {kind} preset exceeds one MiB")
        path.write_bytes(data)
        name = preset.get("inherits", "")
        if name == "":
            return
    raise ValueError(f"Too many levels of {kind} inheritance")


def bundle(
    source: Path,
    destination: Path,
    names: dict[Kind, str],
    *,
    brim_type: str | None,
    surface: str | None,
) -> str:
    if source.is_symlink() or not source.is_dir():
        raise ValueError(
            "Choose a local directory containing machine, process and filament directories"
        )
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a new directory for the profile bundle")
    changes = {}
    if brim_type is not None:
        changes["brim_type"] = brim_type
    if surface is not None:
        changes["curr_bed_type"] = surface
    with tempfile.TemporaryDirectory(dir=destination.parent) as stage:
        target = Path(stage)
        for kind in Kind:
            _chain(
                source,
                target,
                kind,
                names[kind],
                changes if kind is Kind.PROCESS else {},
            )
        profile = load_profile(target)
        shutil.copytree(target, destination)
        return profile.sha256
