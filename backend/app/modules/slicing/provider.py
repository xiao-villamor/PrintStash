from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from io import BufferedReader
from pathlib import Path
from threading import Lock
from typing import Literal, Self

from pydantic import (
    Field,
    JsonValue,
    StrictFloat,
    StrictInt,
    ValidationError,
    model_validator,
)

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models.types import SliceStage
from app.modules.media import stl_reader
from app.modules.printing.production_costing import projected_cost
from app.runtime import process
from app.runtime.process_launcher import LAUNCH_FAILED
from app.schemas.slicing import (
    MAX_GCODE_BYTES,
    MAX_PLATE_BYTES,
    MAX_PLATE_TRIANGLES,
    MAX_SETTINGS_BYTES,
    MAX_SOURCE_BYTES,
    Digest,
    Name,
    SliceEngine,
    SliceOutcome,
    SlicePlan,
    SliceProfile,
    SliceResult,
    SliceValue,
    SlicingEngines,
)

_MAX_REPLY = 512 * 1024


class _Action(StrEnum):
    CATALOG = "catalog"
    VALIDATE = "validate"
    SLICE = "slice"


class _Problem(StrEnum):
    INVALID_SOURCE = "invalid_source"
    UNSUPPORTED_COLOR = "unsupported_color"
    INVALID_PLATE = "invalid_plate"
    NEEDS_SUPPORT = "needs_support"
    INCOMPATIBLE = "incompatible"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


_FAILURES = {
    _Problem.INVALID_SOURCE: ("slicing_invalid_source", ErrorKind.UNPROCESSABLE),
    _Problem.UNSUPPORTED_COLOR: ("slicing_unsupported_color", ErrorKind.UNPROCESSABLE),
    _Problem.INVALID_PLATE: ("slicing_invalid_plate", ErrorKind.UNPROCESSABLE),
    _Problem.NEEDS_SUPPORT: ("slicing_needs_support", ErrorKind.UNPROCESSABLE),
    _Problem.INCOMPATIBLE: ("slicing_incompatible", ErrorKind.UNPROCESSABLE),
    _Problem.FAILED: ("slicing_failed", ErrorKind.UPSTREAM),
    _Problem.UNAVAILABLE: ("slicing_unavailable", ErrorKind.UNAVAILABLE),
    _Problem.TIMEOUT: ("slicing_timeout", ErrorKind.TIMEOUT),
}


class _Refusal(SliceValue):
    code: _Problem
    error: str = Field(max_length=256)


class Catalog(SliceValue):
    engine: Name
    version: Name
    binary_sha256: Digest
    profiles: tuple[SliceProfile, ...] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def unique_profiles(self) -> Self:
        if len({profile.id for profile in self.profiles}) != len(self.profiles):
            raise ValueError("Ambiguous slicing profile")
        return self

    @property
    def identity(self) -> SliceEngine:
        return SliceEngine(
            id="orca",
            name=self.engine,
            version=self.version,
            binary_sha256=self.binary_sha256,
        )


class _Receipt(SliceValue):
    engine: Name
    version: Name
    binary_sha256: Digest
    profile_sha256: Digest
    seconds: StrictFloat = Field(gt=0, le=60_000_000)
    grams: StrictFloat = Field(gt=0, le=1_000_000)
    layers: StrictInt = Field(gt=0, le=1_000_000)
    filament_cost: StrictFloat = Field(ge=0)
    sha256: Digest

    def result(self, plan: SlicePlan) -> SliceResult:
        if (
            self.engine != plan.engine.name
            or self.version != plan.engine.version
            or self.binary_sha256 != plan.engine.binary_sha256
            or self.profile_sha256 != plan.profile.sha256
        ):
            raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        target = plan.target
        material = target.filament if target else None
        return SliceResult(
            sha256=self.sha256,
            seconds=self.seconds,
            grams=self.grams,
            layers=self.layers,
            filament_cost=self.filament_cost,
            cost=projected_cost(
                currency=plan.currency,
                expenses=target.expenses if target else None,
                cost_per_kg=material.cost_per_kg if material else None,
                seconds=self.seconds,
                grams=self.grams,
            ),
            warnings=plan.warnings,
        )


class _Validated(SliceValue):
    valid: Literal[True]


class _Settings(SliceValue):
    machine: dict[str, JsonValue] = Field(min_length=1)
    filament: dict[str, JsonValue] = Field(min_length=1)
    process: dict[str, JsonValue] = Field(min_length=1)
    effective: dict[str, JsonValue] = Field(min_length=1)
    parents: dict[str, list[Digest]]


def enabled() -> bool:
    return bool(settings.slicing_runner or settings.slicing_config)


def require_enabled() -> None:
    if not enabled():
        raise OperationError("slicing_unavailable", kind=ErrorKind.CONFLICT)


def _paths() -> tuple[Path, Path]:
    require_enabled()
    runner = Path(settings.slicing_runner)
    config = Path(settings.slicing_config)
    if (
        sys.platform != "linux"
        or not runner.is_absolute()
        or not config.is_absolute()
        or not runner.is_file()
        or not os.access(runner, os.X_OK)
        or not config.is_file()
        or not os.access(config, os.R_OK)
    ):
        raise OperationError("slicing_unavailable", kind=ErrorKind.UNAVAILABLE)
    return runner, config


def _invoke[T: SliceValue](
    action: _Action,
    directory: Path,
    response: type[T],
    *,
    cancelled: Callable[[], bool],
) -> T:
    runner, config = _paths()
    output = bytearray()
    discovery = action == _Action.CATALOG

    def invalid_reply() -> OperationError:
        if discovery:
            return OperationError("slicing_unavailable", kind=ErrorKind.UNAVAILABLE)
        return OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)

    def consume(chunk: bytes) -> None:
        if len(output) + len(chunk) > _MAX_REPLY:
            raise invalid_reply()
        output.extend(chunk)

    try:
        result = process.supervise(
            str(runner),
            ["--config", str(config), action.value],
            environment={
                "PATH": "/usr/bin:/bin",
                "HOME": str(directory),
                "TMPDIR": str(directory),
                "LANG": "C.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
            },
            directory=directory,
            timeout=15 if discovery else 130,
            cancelled=cancelled,
            consume=consume,
        )
    except process.Cancelled as exc:
        raise OperationError("slicing_cancelled", kind=ErrorKind.CONFLICT) from exc
    except process.TimedOut as exc:
        raise OperationError("slicing_timeout", kind=ErrorKind.TIMEOUT) from exc
    except process.NotStarted as exc:
        raise OperationError("slicing_unavailable", kind=ErrorKind.UNAVAILABLE) from exc
    if result.status == LAUNCH_FAILED:
        raise OperationError("slicing_unavailable", kind=ErrorKind.UNAVAILABLE)
    try:
        if result.status == 0:
            return response.model_validate_json(output)
        if result.status < 0 or discovery:
            raise invalid_reply()
        refusal = _Refusal.model_validate_json(output)
    except ValidationError as exc:
        raise invalid_reply() from exc
    code, kind = _FAILURES[refusal.code]
    raise OperationError(code, kind=kind)


def _never_cancelled() -> bool:
    return False


def catalog() -> Catalog:
    with tempfile.TemporaryDirectory(dir=settings.staging_dir) as work:
        return _invoke(_Action.CATALOG, Path(work), Catalog, cancelled=_never_cancelled)


@dataclass(frozen=True)
class _Discovery:
    installation: tuple[Path, Path]
    deadline: float
    value: Catalog


_discovery_lock = Lock()
_latest: _Discovery | None = None


def discovery() -> Catalog:
    """Share a short-lived display catalog across tabs. Admission always reads afresh."""
    global _latest
    with _discovery_lock:
        installation = _paths()
        if (
            _latest is None
            or _latest.installation != installation
            or _latest.deadline <= time.monotonic()
        ):
            fresh = catalog()
            _latest = _Discovery(installation, time.monotonic() + 10, fresh)
        return _latest.value


def engines() -> SlicingEngines:
    if not enabled():
        return SlicingEngines(engines=(), enabled=False)
    return SlicingEngines(engines=(discovery().identity,), enabled=True)


@contextmanager
def _regular(path: Path, maximum: int, *, output: bool) -> Generator[BufferedReader]:
    problem = (
        OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        if output
        else OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
    )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise problem from exc
    with open(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= maximum
            or (output and info.st_nlink != 1)
        ):
            raise problem
        yield stream


def _copy(source: Path, destination: Path, expected: str, budget: int) -> int:
    digest = hashlib.sha256()
    size = 0
    with (
        _regular(source, min(MAX_SOURCE_BYTES, budget), output=False) as stream,
        destination.open("xb") as target,
    ):
        while chunk := stream.read(1024**2):
            size += len(chunk)
            if size > min(budget, MAX_SOURCE_BYTES):
                raise OperationError("slicing_invalid_source", kind=ErrorKind.TOO_LARGE)
            digest.update(chunk)
            target.write(chunk)
    if digest.hexdigest() != expected:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.CONFLICT)
    return size


def _check_layouts(plan: SlicePlan, files: list[Path]) -> None:
    limits = stl_reader.STLReadLimits(
        max_triangles=MAX_PLATE_TRIANGLES,
        max_source_bytes=MAX_SOURCE_BYTES,
        max_line_bytes=1024,
        deadline=time.monotonic() + 15,
    )
    counts = []
    for path in files:
        binary = stl_reader.binary_stl_info(path)
        if binary:
            counts.append(binary[0])
            continue
        try:
            with path.open("rb") as source:
                header = source.read(84)
                if not header[:9].lstrip().startswith(b"solid") or b"\0" in header:
                    raise stl_reader.InvalidSTL
            counts.append(stl_reader.count_ascii_triangles(path, limits=limits))
        except (OSError, stl_reader.InvalidSTL) as exc:
            raise OperationError(
                "slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE
            ) from exc
    config = plan.configuration
    layouts = (config.objects, *(plate.objects for plate in config.other_plates))
    if sum(counts) > MAX_PLATE_TRIANGLES or any(
        sum(counts[item.source] for item in objects) > MAX_PLATE_TRIANGLES
        for objects in layouts
    ):
        raise OperationError("slicing_invalid_plate", kind=ErrorKind.UNPROCESSABLE)


def _stage(
    plan: SlicePlan,
    source: Path,
    extras: dict[str, Path],
    work: Path,
    *,
    preflight: bool,
) -> None:
    if set(extras) != {item.token for item in plan.extras}:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.CONFLICT)
    remaining = MAX_PLATE_BYTES - _copy(
        source, work / "model.stl", plan.source_sha256, MAX_PLATE_BYTES
    )
    objects = plan.configuration.objects
    active = {obj.source for obj in objects}
    source_ids = {0: 0}
    hashes = []
    inspect_project = preflight and bool(plan.configuration.other_plates)
    files = [work / "model.stl"]
    passive = []
    for index, item in enumerate(plan.extras, 1):
        if index in active:
            compact = len(source_ids)
            source_ids[index] = compact
            hashes.append(item.sha256)
            target = work / f"extra-{compact}.stl"
        elif inspect_project:
            target = work / f"passive-{index}.stl"
            passive.append(target)
        else:
            continue
        remaining -= _copy(extras[item.token], target, item.sha256, remaining)
        files.append(target)
    if inspect_project:
        _check_layouts(plan, files)
        for path in passive:
            path.unlink()
    request = {
        "profile_id": plan.profile.id,
        "profile_sha256": plan.profile.sha256,
        "source_sha256": plan.source_sha256,
        "binary_sha256": plan.engine.binary_sha256,
        "settings": plan.configuration.settings.model_dump(mode="json"),
        "objects": [
            {**obj.model_dump(), "source": source_ids[obj.source]} for obj in objects
        ],
        "extra_sha256": hashes,
    }
    (work / "request.json").write_text(json.dumps(request), encoding="utf-8")


def validate_plate(
    plan: SlicePlan, source: Path, extras: dict[str, Path], directory: Path
) -> None:
    with tempfile.TemporaryDirectory(dir=directory) as work:
        _stage(plan, source, extras, Path(work), preflight=True)
        _invoke(_Action.VALIDATE, Path(work), _Validated, cancelled=_never_cancelled)


def slice_plate(
    plan: SlicePlan,
    source: Path,
    extras: dict[str, Path],
    directory: Path,
    *,
    cancelled: Callable[[], bool],
    progress: Callable[[SliceStage], None],
) -> SliceOutcome:
    with tempfile.TemporaryDirectory(dir=directory) as work:
        path = Path(work)
        _stage(plan, source, extras, path, preflight=False)
        progress(SliceStage.SLICING)
        receipt = _invoke(_Action.SLICE, path, _Receipt, cancelled=cancelled)
        progress(SliceStage.CHECKING)
        result = receipt.result(plan)
        try:
            with _regular(
                path / "settings.json", MAX_SETTINGS_BYTES, output=True
            ) as stream:
                snapshots = _Settings.model_validate_json(
                    stream.read(MAX_SETTINGS_BYTES + 1)
                )
        except ValidationError as exc:
            raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM) from exc
        generated = path / "result.gcode"
        with _regular(generated, MAX_GCODE_BYTES, output=True) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != result.sha256:
                raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        if cancelled():
            raise OperationError("slicing_cancelled", kind=ErrorKind.CONFLICT)
        outcome = SliceOutcome(
            result=result, effective_settings=snapshots.model_dump(mode="json")
        )
        os.link(generated, directory / "plate.gcode", follow_symlinks=False)
        return outcome
