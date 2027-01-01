"""Bounded file reads and strict JSON framing shared across the runner."""

import json
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

MIB = 1024**2
MAX_SOURCE = 50 * MIB
MAX_PLATE = 100_000_084
MAX_REQUEST = 65536
MAX_REPLY = 512 * 1024
MAX_SNAPSHOT = 4 * MIB
MAX_GCODE = 256 * MIB


@contextmanager
def regular(
    path: Path | str, limit: int, *, directory: int | None = None, output: bool = False
) -> Generator[BinaryIO, None, None]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (output and info.st_nlink != 1):
            raise ValueError("Expected a regular file")
        if not 0 < info.st_size <= limit:
            raise ValueError("Empty file or file exceeds its size limit")
        yield stream


def read_regular(path: Path, limit: int) -> bytes:
    try:
        with regular(path, limit) as stream:
            size = os.fstat(stream.fileno()).st_size
            data = stream.read(size + 1)
            if len(data) != size:
                raise ValueError("File changed size during staging")
            return data
    except OSError as exc:
        raise ValueError("Expected a readable regular file") from exc


def _unique_settings(pairs: list[tuple[str, object]]) -> dict:
    settings = dict(pairs)
    if len(settings) != len(pairs):
        raise ValueError("JSON contains duplicate keys")
    return settings


def _invalid_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def json_object(data: bytes, kind: str) -> dict:
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_settings,
            parse_constant=_invalid_constant,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid {kind} JSON") from exc
    if isinstance(value, dict):
        return value
    raise ValueError(f"Expected an object for {kind}")


def publish(staging: Path, work: Path) -> None:
    os.link(staging / "settings.json", work / "settings.json")
    try:
        os.link(staging / "result.gcode", work / "result.gcode")
    except OSError:
        (work / "settings.json").unlink()
        raise
