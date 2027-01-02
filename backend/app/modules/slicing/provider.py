from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from io import BufferedReader
from pathlib import Path
from threading import Lock
from typing import Literal, Self

from printstash_core.files import publish_staged_file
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
from app.modules.slicing import registry
from app.runtime import process
from app.runtime.process_launcher import LAUNCH_FAILED
from app.schemas.slicing import (
    MAX_GCODE_BYTES,
    MAX_PLATE_BYTES,
    MAX_PLATE_TRIANGLES,
    MAX_SETTINGS_BYTES,
    MAX_SOURCE_BYTES,
    Capabilities,
    Digest,
    FilamentSlot,
    FilamentWeights,
    Name,
    SliceEngine,
    SliceOutcome,
    SlicePlan,
    SliceProfile,
    SliceResult,
    SliceValue,
    SlicingEngines,
    UnavailableSliceEngine,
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
    LAYER_MISMATCH = "layer_mismatch"
    INCOMPATIBLE = "incompatible"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


_FAILURES = {
    _Problem.INVALID_SOURCE: ("slicing_invalid_source", ErrorKind.UNPROCESSABLE),
    _Problem.UNSUPPORTED_COLOR: ("slicing_unsupported_color", ErrorKind.UNPROCESSABLE),
    _Problem.INVALID_PLATE: ("slicing_invalid_plate", ErrorKind.UNPROCESSABLE),
    _Problem.LAYER_MISMATCH: ("slicing_layer_mismatch", ErrorKind.UNPROCESSABLE),
    _Problem.NEEDS_SUPPORT: ("slicing_needs_support", ErrorKind.UNPROCESSABLE),
    _Problem.INCOMPATIBLE: ("slicing_incompatible", ErrorKind.UNPROCESSABLE),
    _Problem.FAILED: ("slicing_failed", ErrorKind.UPSTREAM),
    _Problem.UNAVAILABLE: ("slicing_unavailable", ErrorKind.UNAVAILABLE),
    _Problem.TIMEOUT: ("slicing_timeout", ErrorKind.TIMEOUT),
}


class _Refusal(SliceValue):
    code: _Problem
    error: str = Field(max_length=256)


class _CatalogReply(SliceValue):
    capabilities: Capabilities = Field(default=(), exclude_if=lambda items: not items)
    engine: Name
    version: Name
    binary_sha256: Digest
    profiles: tuple[SliceProfile, ...] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def unique_profiles(self) -> Self:
        if len({profile.id for profile in self.profiles}) != len(self.profiles):
            raise ValueError("Ambiguous slicing profile")
        return self


class Catalog(_CatalogReply):
    binding: registry.Binding | None = Field(default=None, exclude=True)

    @property
    def identity(self) -> SliceEngine:
        return SliceEngine(
            id=self.binding.id if self.binding else registry.LEGACY_ID,
            label=self.binding.label if self.binding else None,
            execution=self.binding.execution if self.binding else None,
            provider_sha256=self.binding.provider_sha256 if self.binding else None,
            capabilities=self.capabilities,
            name=self.engine,
            version=self.version,
            binary_sha256=self.binary_sha256,
        )


class Receipt(SliceValue):
    warnings: tuple[Literal["travel_only_last_layer"], ...] = Field(
        default=(), max_length=1
    )
    filament_grams: FilamentWeights = ()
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
            (self.warnings and self.layers < 2)
            or len(self.filament_grams) != len(plan.configuration.filaments)
            or (
                self.filament_grams
                and abs(sum(self.filament_grams) - self.grams) > 0.00025
            )
            or self.engine != plan.engine.name
            or self.version != plan.engine.version
            or self.binary_sha256 != plan.engine.binary_sha256
            or self.profile_sha256 != plan.profile.sha256
        ):
            raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        target = plan.target
        material = target.filament if target else None
        weights = self.filament_grams or (self.grams,)
        return SliceResult(
            sha256=self.sha256,
            seconds=self.seconds,
            grams=self.grams,
            filament_grams=self.filament_grams,
            layers=self.layers,
            filament_cost=self.filament_cost,
            cost=projected_cost(
                currency=plan.currency,
                expenses=target.expenses if target else None,
                cost_per_kg=material.cost_per_kg if material else None,
                seconds=self.seconds,
                grams=weights[0],
                extra_materials=tuple(
                    (grams, item.filament.cost_per_kg if item.filament else None)
                    for grams, item in zip(
                        weights[1:], plan.additional_materials, strict=True
                    )
                ),
            ),
            warnings=(*plan.warnings, *self.warnings),
        )


class _Validated(SliceValue):
    valid: Literal[True]


class _FilamentSnapshot(FilamentSlot):
    parents: tuple[Digest, ...] = Field(max_length=32)
    filament: dict[str, JsonValue] = Field(min_length=1)


class _Settings(SliceValue):
    filaments: tuple[_FilamentSnapshot, ...] = Field(
        default=(), max_length=4, exclude_if=lambda items: not items
    )
    machine: dict[str, JsonValue] = Field(min_length=1)
    filament: dict[str, JsonValue] = Field(min_length=1)
    process: dict[str, JsonValue] = Field(min_length=1)
    effective: dict[str, JsonValue] = Field(min_length=1)
    parents: dict[str, list[Digest]]

    def matches(self, plan: SlicePlan) -> bool:
        slots = plan.configuration.filaments
        return len(slots) == len(self.filaments) and all(
            snapshot.supply is None
            and (snapshot.profile_id, snapshot.profile_sha256, snapshot.color)
            == (item.profile_id, item.profile_sha256, item.color)
            for snapshot, item in zip(self.filaments, slots, strict=True)
        )


def enabled() -> bool:
    return bool(registry.providers())


def require_enabled() -> None:
    if not enabled():
        raise OperationError("slicing_unavailable", kind=ErrorKind.CONFLICT)


def _invoke[T: SliceValue](
    installation: registry.Installation,
    action: _Action,
    directory: Path,
    response: type[T],
    *,
    cancelled: Callable[[], bool],
) -> T:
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
            str(installation.runner),
            ["--config", str(installation.config), action.value],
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


def _catalog(installation: registry.Installation) -> Catalog:
    with tempfile.TemporaryDirectory(dir=settings.staging_dir) as work:
        reply = _invoke(
            installation,
            _Action.CATALOG,
            Path(work),
            _CatalogReply,
            cancelled=_never_cancelled,
        )
    result = Catalog(
        engine=reply.engine,
        version=reply.version,
        binary_sha256=reply.binary_sha256,
        profiles=reply.profiles,
        capabilities=reply.capabilities,
        binding=installation.binding,
    )
    if installation.binding:
        registry.assigned(result.identity)
    return result


def catalog(engine_id: str = registry.LEGACY_ID) -> Catalog:
    return _catalog(registry.select(engine_id).resolve())


@dataclass(frozen=True)
class _Discovery:
    installation: registry.Installation
    deadline: float
    value: Catalog


@dataclass
class _Display:
    lock: Lock = field(default_factory=Lock)
    latest: _Discovery | None = None


@lru_cache(maxsize=registry.MAX_PROVIDERS)
def _display(_engine_id: str) -> _Display:
    return _Display()


def _discover(provider: registry.Provider) -> Catalog:
    display = _display(provider.id)
    with display.lock:
        installation = provider.resolve()
        latest = display.latest
        if (
            latest
            and latest.installation == installation
            and latest.deadline > time.monotonic()
        ):
            return latest.value
        fresh = _catalog(installation)
        display.latest = _Discovery(installation, time.monotonic() + 10, fresh)
        return fresh


def discovery(engine_id: str = registry.LEGACY_ID) -> Catalog:
    """Share display data for one installation. Admission always reads afresh."""
    return _discover(registry.select(engine_id))


def _probe(provider: registry.Provider) -> SliceEngine | UnavailableSliceEngine:
    try:
        return _discover(provider).identity
    except OperationError as exc:
        if provider.registration is None or exc.code not in (
            "slicing_unavailable",
            "slicing_timeout",
            "slicing_stale",
        ):
            raise
        return provider.registration


def engines() -> SlicingEngines:
    configured = registry.providers()
    if not configured:
        return SlicingEngines(engines=(), enabled=False)
    if len(configured) == 1:
        results = (_probe(configured[0]),)
    else:
        with ThreadPoolExecutor(
            max_workers=len(configured), thread_name_prefix="slicing-discovery"
        ) as pool:
            results = tuple(pool.map(_probe, configured))
    return SlicingEngines(
        engines=tuple(item for item in results if isinstance(item, SliceEngine)),
        unavailable=tuple(
            item for item in results if isinstance(item, UnavailableSliceEngine)
        ),
        enabled=True,
    )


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
        or any(
            painted.last >= counts[item.source]
            for item in objects
            for painted in (*item.supports, *item.colors)
        )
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
) -> float | None:
    if set(extras) != {item.token for item in plan.extras}:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.CONFLICT)
    if plan.project:
        from .imports import checked_parts

        parts = checked_parts(plan, source, work.parent)
        inputs = list(zip(parts, plan.project.parts, strict=True))
    else:
        inputs = [
            (source, plan.source_sha256),
            *((extras[item.token], item.sha256) for item in plan.extras),
        ]
    remaining = MAX_PLATE_BYTES
    objects = plan.configuration.objects
    active = {obj.source for obj in objects}
    source_ids: dict[int, int] = {}
    hashes = []
    inspect_project = preflight and (
        plan.engine.execution == "browser"
        or bool(plan.configuration.other_plates)
        or any(obj.colors or obj.supports for obj in objects)
    )
    files = []
    passive = []
    for index, (mesh, digest) in enumerate(inputs):
        if index in active:
            compact = len(source_ids)
            source_ids[index] = compact
            hashes.append(digest)
            target = work / (f"extra-{compact}.stl" if compact else "model.stl")
        elif inspect_project:
            target = work / f"passive-{index}.stl"
            passive.append(target)
        else:
            continue
        remaining -= _copy(mesh, target, digest, remaining)
        files.append(target)
    if inspect_project:
        _check_layouts(plan, files)
        if plan.engine.execution == "browser":
            from .browser_geometry import check_plate

            return check_plate(plan, files)
        for path in passive:
            path.unlink()
    request = {
        "profile_id": plan.profile.id,
        "profile_sha256": plan.profile.sha256,
        "source_sha256": hashes[0],
        "binary_sha256": plan.engine.binary_sha256,
        "settings": plan.configuration.settings.model_dump(mode="json"),
        "objects": [
            {**obj.model_dump(), "source": source_ids[obj.source]} for obj in objects
        ],
        "extra_sha256": hashes[1:],
    }
    if plan.configuration.filaments:
        request["filaments"] = [
            slot.model_dump(exclude={"supply"}) for slot in plan.configuration.filaments
        ]
    payload = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > 1024**2:
        raise OperationError("slicing_invalid_plate", kind=ErrorKind.TOO_LARGE)
    (work / "request.json").write_bytes(payload)
    return None


def validate_plate(
    plan: SlicePlan, source: Path, extras: dict[str, Path], directory: Path
) -> float | None:
    """Browser jobs also need the measured height to check the uploaded toolpath."""
    with tempfile.TemporaryDirectory(dir=directory) as work:
        height = _stage(plan, source, extras, Path(work), preflight=True)
        if plan.engine.execution == "browser":
            return height
        installation = registry.assigned(plan.engine)
        _invoke(
            installation,
            _Action.VALIDATE,
            Path(work),
            _Validated,
            cancelled=_never_cancelled,
        )
        if installation.binding:
            registry.assigned(plan.engine)
    return None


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
        installation = registry.assigned(plan.engine)
        receipt = _invoke(
            installation, _Action.SLICE, path, Receipt, cancelled=cancelled
        )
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
        if not snapshots.matches(plan):
            raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        generated = path / "result.gcode"
        with _regular(generated, MAX_GCODE_BYTES, output=True) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != result.sha256:
                raise OperationError("slicing_failed", kind=ErrorKind.UPSTREAM)
        if cancelled():
            raise OperationError("slicing_cancelled", kind=ErrorKind.CONFLICT)
        outcome = SliceOutcome(
            result=result, effective_settings=snapshots.model_dump(mode="json")
        )
        if installation.binding:
            registry.assigned(plan.engine)
        publish_staged_file(generated, directory / "plate.gcode")
        return outcome
