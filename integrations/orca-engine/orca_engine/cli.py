"""One local invocation handles exactly one discovery, validation or slice request."""

import argparse
import json
import os
import re
import signal
import tempfile
from dataclasses import replace
from enum import StrEnum
from pathlib import Path

from . import ENGINE, VERSION, sandbox
from .bundle import bundle
from .errors import Code, Refusal
from .files import MAX_REPLY, MAX_REQUEST, MIB, json_object, publish, read_regular
from .inputs import prepare_inputs
from .output import validate_output
from .palette import resolve_palette
from .profiles import BUILD_SURFACES, Kind, Profile, load_profile


class Operation(StrEnum):
    CATALOG = "catalog"
    VALIDATE = "validate"
    SLICE = "slice"
    FINGERPRINT = "fingerprint"
    BUNDLE = "bundle"


def _directory(value: object) -> Path:
    if not isinstance(value, str):
        raise Refusal(Code.UNAVAILABLE, "Expected an absolute local directory")
    path = Path(value)
    if (
        not path.is_absolute()
        or path == Path("/")
        or path.is_symlink()
        or not path.is_dir()
    ):
        raise Refusal(Code.UNAVAILABLE, "Check local installation directories")
    return path


def _approved(entry: object) -> Profile:
    if not isinstance(entry, dict) or set(entry) != {"directory", "sha256"}:
        raise Refusal(
            Code.INCOMPATIBLE, "Expected an approved profile directory and SHA-256"
        )
    try:
        profile = load_profile(_directory(entry["directory"]))
    except ValueError as exc:
        raise Refusal(Code.INCOMPATIBLE, str(exc)) from exc
    if profile.sha256 != entry["sha256"]:
        raise Refusal(
            Code.INCOMPATIBLE,
            "A profile changed since approval. Review it before slicing.",
        )
    return profile


def _plate(
    work: Path, engine: sandbox.Installation, profiles: dict, operation: Operation
) -> dict:
    try:
        request = json_object(
            read_regular(work / "request.json", MAX_REQUEST), "request"
        )
    except ValueError as exc:
        raise Refusal(Code.INVALID_PLATE, "Expected a valid plate request") from exc
    if set(request) - {"extra_sha256", "filaments"} != {
        "binary_sha256",
        "source_sha256",
        "profile_id",
        "profile_sha256",
        "objects",
        "settings",
    }:
        raise Refusal(
            Code.INVALID_PLATE,
            "Expected a source, profile, engine, settings and objects",
        )
    profile_id = request["profile_id"]
    if not isinstance(profile_id, str) or profile_id not in profiles:
        raise Refusal(Code.INCOMPATIBLE, "Choose a configured profile")
    profile = _approved(profiles[profile_id])
    if (
        request["binary_sha256"] != engine.sha256
        or request["profile_sha256"] != profile.sha256
    ):
        raise Refusal(
            Code.INCOMPATIBLE, "Engine or profile changed. Validate the plate again."
        )
    palette = resolve_palette(
        request.get("filaments", []),
        profile_id,
        profile,
        lambda key: _approved(profiles.get(key)),
    )
    extras = request.get("extra_sha256", [])
    if not isinstance(extras, list) or len(extras) > 15:
        raise Refusal(
            Code.INVALID_PLATE, "Expected a list of up to fifteen extra sources"
        )
    hashes = [request["source_sha256"], *extras]
    if not all(
        isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
        for value in hashes
    ):
        raise Refusal(Code.INVALID_SOURCE, "A source is missing its SHA-256 digest")
    try:
        slots = len(palette) or 1
        applied = profile.apply(request["settings"], slots=slots)
        palette = tuple(
            replace(
                slot,
                profile=applied
                if slot.profile is profile
                else slot.profile.apply(request["settings"], slots=slots),
            )
            for slot in palette
        )
    except (ValueError, OverflowError) as exc:
        raise Refusal(
            Code.INCOMPATIBLE, "Check the process settings, material and nozzle"
        ) from exc
    objects = request["objects"]
    if operation is Operation.VALIDATE:
        prepare_inputs(work, hashes, objects, applied, None, palette)
        return {"valid": True}
    with tempfile.TemporaryDirectory(dir=work) as private:
        inputs = Path(private) / "inputs"
        project_triangles = prepare_inputs(
            work, hashes, objects, applied, inputs, palette
        )
        with sandbox.run(
            engine,
            inputs,
            len(objects),
            project=project_triangles is not None,
            slots=len(palette) or 1,
        ) as output:
            receipt = validate_output(
                output,
                applied,
                len(objects),
                Path(private),
                palette=palette,
                project_triangles=project_triangles,
            )
        publish(Path(private), work)
        return receipt


def execute(config_path: Path, operation: Operation) -> dict:
    config = json_object(read_regular(config_path, MIB), "configuration")
    if set(config) - {"libraries"} != {"app", "binary_sha256", "profiles"}:
        raise Refusal(
            Code.UNAVAILABLE,
            "Expected an installation path, binary SHA-256 and approved profiles",
        )
    profiles = config["profiles"]
    if (
        not isinstance(profiles, dict)
        or not 1 <= len(profiles) <= 64
        or not all(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", key) for key in profiles
        )
    ):
        raise Refusal(
            Code.INCOMPATIBLE,
            "Configure between one and 64 profiles with unique short IDs",
        )
    app = _directory(config["app"])
    libraries = _directory(config["libraries"]) if "libraries" in config else None
    with sandbox.installed(
        app, libraries, config["binary_sha256"], operation is Operation.SLICE
    ) as engine:
        identity = {
            "engine": ENGINE,
            "version": VERSION,
            "binary_sha256": engine.sha256,
        }
        if operation is Operation.CATALOG:
            rows = []
            for key, entry in profiles.items():
                rows.append(_approved(entry).describe(key))
            capabilities = ["object_settings", "support_paint", "modifiers"]
            if any(row.get("multicolor") for row in rows):
                capabilities.extend(["multicolor", "color_paint"])
            with sandbox.run(engine):
                return identity | {"profiles": rows, "capabilities": capabilities}
        receipt = _plate(Path.cwd(), engine, profiles, operation)
        return identity | receipt if operation is Operation.SLICE else receipt


def _timeout(signum: int, frame: object) -> None:
    raise Refusal(Code.TIMEOUT, "The engine operation timed out")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", type=Path)
    actions = parser.add_subparsers(dest="operation", required=True)
    for operation in (Operation.CATALOG, Operation.VALIDATE, Operation.SLICE):
        actions.add_parser(operation.value)
    fingerprint = actions.add_parser(
        "fingerprint", help="Verify a local bundle and print its SHA-256"
    )
    fingerprint.add_argument("directory", type=Path)
    prepare = actions.add_parser(
        "bundle", allow_abbrev=False, help="Materialize named local presets for review"
    )
    prepare.add_argument("source", type=Path)
    prepare.add_argument("destination", type=Path)
    for kind in Kind:
        prepare.add_argument(f"--{kind}", required=True)
    prepare.add_argument("--brim-type")
    prepare.add_argument("--surface", choices=sorted(BUILD_SURFACES))
    args = parser.parse_args()
    args.operation = Operation(args.operation)
    if args.operation in (Operation.BUNDLE, Operation.FINGERPRINT):
        if args.config is not None:
            parser.error("bundle and fingerprint do not use --config")
    elif args.config is None or not args.config.is_absolute():
        parser.error("supply an absolute --config path")
    return args


def _operator(options: argparse.Namespace) -> dict:
    try:
        if options.operation is Operation.FINGERPRINT:
            return {"sha256": load_profile(options.directory).sha256}
        digest = bundle(
            options.source,
            options.destination,
            {kind: getattr(options, kind) for kind in Kind},
            brim_type=options.brim_type,
            surface=options.surface,
        )
        return {"sha256": digest}
    except ValueError as exc:
        raise Refusal(Code.INCOMPATIBLE, str(exc)) from exc


def main() -> int:
    options = _parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGALRM, _timeout)
    signal.alarm(120)
    try:
        if options.operation in (Operation.BUNDLE, Operation.FINGERPRINT):
            result = _operator(options)
        else:
            result = execute(options.config, options.operation)
        data = json.dumps(result, allow_nan=False)
        if len(data) > MAX_REPLY:
            raise Refusal(
                Code.UNAVAILABLE, "The profile catalog exceeds its size limit"
            )
    except Refusal as exc:
        print(json.dumps({"code": exc.code, "error": str(exc)}))
        return 1
    except (ValueError, OSError, OverflowError, RecursionError):
        print(
            json.dumps(
                {
                    "code": Code.UNAVAILABLE,
                    "error": "Check the installed engine, profiles and local permissions",
                }
            )
        )
        return 1
    print(data)
    return 0
