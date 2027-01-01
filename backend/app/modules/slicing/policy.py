"""Installation-local exclusions. Only the operator's registry can grant access."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from pydantic import Field, StrictInt

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.topology import try_lease
from app.schemas.slicing import Identifier, SliceValue

_NAME = ".slicing-policy.json"
_LIMIT = 64 * 1024


class Policy(SliceValue):
    version: StrictInt = Field(gt=0, lt=2**53)
    disabled: tuple[Identifier, ...] = Field(max_length=512)

    def change(self, engine_id: str, enabled: bool) -> Policy:
        disabled = set(self.disabled)
        if enabled:
            disabled.discard(engine_id)
        else:
            disabled.add(engine_id)
        return Policy(version=self.version + 1, disabled=tuple(sorted(disabled)))


@contextmanager
def _directory() -> Generator[int]:
    try:
        fd = os.open(
            Path(settings.data_root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        try:
            yield fd
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError) as exc:
        raise OperationError(
            "slicing_policy_invalid", kind=ErrorKind.UNAVAILABLE
        ) from exc


def _read(directory: int) -> Policy:
    try:
        fd = os.open(
            _NAME, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory
        )
    except FileNotFoundError:
        return Policy(version=1, disabled=())
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= _LIMIT
        ):
            raise ValueError("Invalid engine policy file")
        raw = stream.read(info.st_size + 1)
    saved = Policy.model_validate_json(raw)
    if len(raw) != info.st_size or saved.model_dump_json().encode() != raw:
        raise ValueError("Invalid engine policy encoding")
    return saved


def read() -> Policy:
    with _directory() as directory:
        return _read(directory)


def _save(directory: int, state: Policy) -> None:
    pending = f"{_NAME}.{uuid4().hex}"
    fd = os.open(
        pending,
        os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(state.model_dump_json().encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, _NAME, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(pending, dir_fd=directory)
        raise
    os.fsync(directory)


def update[T](apply: Callable[[Policy], tuple[Policy, T]]) -> T:
    with _directory() as directory:
        lease = try_lease("slicing-policy")
        if lease is None:
            raise OperationError(
                "slicing_busy", kind=ErrorKind.BUSY, retry_after_seconds=1
            )
        with lease:
            changed, receipt = apply(_read(directory))
            _save(directory, changed)
            return receipt
