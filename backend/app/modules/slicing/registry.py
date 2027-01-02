"""Resolve operator-installed slicers without accepting caller-selected paths."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Self

from pydantic import Field, StrictBool, field_validator, model_validator

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.modules.slicing import policy
from app.schemas.slicing import (
    BROWSER_ENGINE_ID,
    Digest,
    SliceEngine,
    SliceValue,
    UnavailableSliceEngine,
)

MAX_PROVIDERS = 4
LEGACY_ID = "orca"
_MAX_REGISTRY_BYTES = 64 * 1024
_MAX_CONFIG_BYTES = 1024**2
_MAX_RUNNER_BYTES = 64 * 1024**2


class _Entry(UnavailableSliceEngine):
    runner: Path
    config: Path
    enabled: StrictBool

    @field_validator("label")
    @classmethod
    def visible_label(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError("Expected a visible provider label")
        return value

    @field_validator("runner", "config")
    @classmethod
    def absolute_path(cls, value: Path) -> Path:
        if not value.is_absolute() or not str(value).isprintable():
            raise ValueError("Expected an absolute local path")
        return value


class _Registry(SliceValue):
    providers: tuple[_Entry, ...] = Field(max_length=MAX_PROVIDERS)

    @model_validator(mode="after")
    def check_identifiers(self) -> Self:
        if any(
            item.id == BROWSER_ENGINE_ID or item.execution == "browser"
            for item in self.providers
        ):
            raise ValueError("Browser execution uses its own pinned runtime")
        if len({item.id for item in self.providers}) != len(self.providers):
            raise ValueError("Duplicate provider ID")
        return self


class Binding(UnavailableSliceEngine):
    provider_sha256: Digest


@dataclass(frozen=True)
class Installation:
    runner: Path
    config: Path
    binding: Binding | None


@dataclass(frozen=True)
class Provider:
    runner: Path
    config: Path
    registration: UnavailableSliceEngine | None

    @property
    def id(self) -> str:
        return self.registration.id if self.registration else LEGACY_ID

    def resolve(self) -> Installation:
        if (
            sys.platform != "linux"
            or not self.runner.is_absolute()
            or not self.config.is_absolute()
            or not self.runner.is_file()
            or not os.access(self.runner, os.X_OK)
            or not self.config.is_file()
            or not os.access(self.config, os.R_OK)
        ):
            raise OperationError("slicing_unavailable", kind=ErrorKind.UNAVAILABLE)
        if self.registration is None:
            return Installation(self.runner, self.config, None)
        try:
            runner = self.runner.resolve(strict=True)
            config = self.config.resolve(strict=True)
            stamp = json.dumps(
                {
                    "provider": self.registration.model_dump(),
                    "runner": [
                        str(self.runner),
                        str(runner),
                        _digest(runner, _MAX_RUNNER_BYTES),
                    ],
                    "config": [
                        str(self.config),
                        str(config),
                        _digest(config, _MAX_CONFIG_BYTES),
                    ],
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise OperationError(
                "slicing_unavailable", kind=ErrorKind.UNAVAILABLE
            ) from exc
        return Installation(
            runner,
            config,
            Binding(
                id=self.registration.id,
                label=self.registration.label,
                execution=self.registration.execution,
                provider_sha256=hashlib.sha256(stamp.encode()).hexdigest(),
            ),
        )


@contextmanager
def _regular(path: Path, limit: int) -> Generator[BufferedReader]:
    if not path.is_absolute():
        raise ValueError("Expected an absolute local file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
            raise ValueError("Invalid operator file")
        yield stream
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_ctime_ns,
        ):
            raise ValueError("Operator file changed during discovery")


def _digest(path: Path, limit: int) -> str:
    checksum = hashlib.sha256()
    with _regular(path, limit) as stream:
        remaining = limit
        while chunk := stream.read(min(remaining + 1, 1024**2)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Operator file exceeds the configured budget")
            checksum.update(chunk)
    return checksum.hexdigest()


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate provider key")
    return result


def provisioned() -> tuple[Provider, ...]:
    configured = settings.slicing_providers
    if not configured:
        if not (settings.slicing_runner or settings.slicing_config):
            return ()
        return (
            Provider(
                Path(settings.slicing_runner), Path(settings.slicing_config), None
            ),
        )
    try:
        with _regular(Path(configured), _MAX_REGISTRY_BYTES) as stream:
            data = stream.read(_MAX_REGISTRY_BYTES + 1)
        if len(data) > _MAX_REGISTRY_BYTES:
            raise ValueError("Registry exceeds its size limit")
        registry = _Registry.model_validate(json.loads(data, object_pairs_hook=_unique))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise OperationError(
            "slicing_registry_invalid", kind=ErrorKind.UNAVAILABLE
        ) from exc
    return tuple(
        Provider(
            item.runner,
            item.config,
            UnavailableSliceEngine(
                id=item.id, label=item.label, execution=item.execution
            ),
        )
        for item in registry.providers
        if item.enabled
    )


def providers() -> tuple[Provider, ...]:
    installed = provisioned()
    if not installed:
        return ()
    disabled = policy.read().disabled
    return tuple(entry for entry in installed if entry.id not in disabled)


def select(engine_id: str, *, admitted: bool = False) -> Provider:
    entries = providers()
    for entry in entries:
        if engine_id == entry.id:
            return entry
    if admitted:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    kind = ErrorKind.NOT_FOUND if entries else ErrorKind.CONFLICT
    raise OperationError("slicing_unavailable", kind=kind)


def assigned(engine: SliceEngine) -> Installation:
    provider = select(engine.id, admitted=engine.provider_sha256 is not None)
    if (provider.registration is None) != (engine.provider_sha256 is None):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    installation = provider.resolve()
    binding = installation.binding
    if binding and (
        engine.provider_sha256 != binding.provider_sha256
        or engine.execution != binding.execution
        or engine.label != binding.label
    ):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return installation
