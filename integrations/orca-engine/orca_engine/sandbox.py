"""Start only the pinned OrcaSlicer binary in a fresh, bounded Linux namespace."""

import fcntl
import hashlib
import json
import os
import resource
import select
import stat
import subprocess
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import ENGINE, VERSION
from .errors import Code, Refusal
from .files import MIB
from .output import engine_failure

_OUTPUT_SIZE = 288 * MIB
_LOADER = "/lib64/ld-linux-x86-64.so.2"
_SYSTEM_LIBS = "/lib/x86_64-linux-gnu"


@dataclass(frozen=True)
class Installation:
    app: Path
    libraries: Path | None
    binary: BinaryIO
    sha256: str


@contextmanager
def installed(
    app: Path, libraries: Path | None, expected: str, exclusive: bool
) -> Generator[Installation, None, None]:
    path = app / "bin" / "orca-slicer"
    if not os.access(path, os.X_OK):
        raise Refusal(Code.UNAVAILABLE, "Install an executable OrcaSlicer binary")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as binary:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 512 * MIB:
            raise Refusal(Code.UNAVAILABLE, "Invalid OrcaSlicer binary")
        if exclusive:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal(Code.UNAVAILABLE, "The local engine is busy") from exc
        actual = hashlib.file_digest(binary, "sha256").hexdigest()
        if expected != actual:
            raise Refusal(Code.UNAVAILABLE, "The OrcaSlicer binary has changed")
        yield Installation(app, libraries, binary, actual)


def _command(
    engine: Installation,
    status: int,
    block: int,
    inputs: Path | None,
    count: int,
    *,
    project: bool = False,
    slots: int = 1,
) -> list[str]:
    app_libs = "/app/lib/orca-runtime:/app/bin:/app/lib"
    arguments = [
        "/usr/bin/bwrap",
        "--clearenv",
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--assert-userns-disabled",
        "--cap-drop",
        "ALL",
        "--new-session",
        "--die-with-parent",
        "--info-fd",
        str(status),
        "--block-fd",
        str(block),
        "--ro-bind",
        _SYSTEM_LIBS,
        _SYSTEM_LIBS,
        "--ro-bind",
        _LOADER,
        _LOADER,
        "--ro-bind",
        str(engine.app),
        "/app",
        "--ro-bind-fd",
        str(engine.binary.fileno()),
        "/app/bin/orca-slicer",
        "--proc",
        "/proc",
        "--remount-ro",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        str(8 * MIB),
        "--tmpfs",
        "/dev/shm",
        "--remount-ro",
        "/dev",
        "--size",
        str(16 * MIB),
        "--tmpfs",
        "/tmp",
        "--size",
        str(64 * MIB),
        "--tmpfs",
        "/work",
        "--chdir",
        "/work",
        "--size",
        str(_OUTPUT_SIZE),
        "--tmpfs",
        "/out",
        "--setenv",
        "APPDIR",
        "/app",
        "--setenv",
        "HOME",
        "/work",
        "--setenv",
        "TMPDIR",
        "/work",
        "--setenv",
        "LC_ALL",
        "C",
        "--setenv",
        "GSETTINGS_BACKEND",
        "memory",
    ]
    if engine.libraries is not None:
        arguments += ["--ro-bind", str(engine.libraries), "/deps"]
        app_libs += ":/deps"
    if inputs is not None:
        arguments += ["--ro-bind", str(inputs), "/input"]
    arguments += [
        "--setenv",
        "LD_LIBRARY_PATH",
        app_libs,
        "--remount-ro",
        "/",
        "--",
        "/app/bin/orca-slicer",
    ]
    if inputs is None:
        return arguments + ["--help"]
    materials = [
        "/input/filament.json",
        *(f"/input/filament-{i}.json" for i in range(2, slots + 1)),
    ]
    sources = (
        ["/input/project.3mf"]
        if project
        else [f"/input/object-{i}.stl" for i in range(count)]
    )
    return arguments + [
        "--datadir",
        "/work/data",
        "--load-settings",
        "/input/machine.json;/input/process.json",
        "--load-filaments",
        ";".join(materials),
        "--orient",
        "0",
        "--arrange",
        "0",
        "--strict",
        "--skip-modified-gcodes",
        "--export-statistics",
        "--export-settings",
        "/out/effective.json",
        "--slice",
        "0",
        "--outputdir",
        "/out",
        *sources,
    ]


@contextmanager
def _output_volume(
    status: BinaryIO, proc: subprocess.Popen
) -> Generator[int, None, None]:
    if not select.select([status], [], [], 5)[0]:
        raise Refusal(Code.UNAVAILABLE, "Bubblewrap did not start")
    try:
        info = json.loads(status.read(4096))
        child = info["child-pid"]
    except (ValueError, TypeError, KeyError) as exc:
        raise Refusal(
            Code.UNAVAILABLE, "Enable Bubblewrap with unprivileged user namespaces"
        ) from exc
    if type(child) is not int or child <= 1:
        raise Refusal(Code.UNAVAILABLE, "Invalid Bubblewrap child")
    deadline = time.monotonic() + 5
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            fd = os.open(
                f"/proc/{child}/root/out", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
        except FileNotFoundError:
            time.sleep(0.005)
            continue
        try:
            volume = os.fstatvfs(fd)
            if (
                volume.f_blocks * volume.f_frsize != _OUTPUT_SIZE
                or os.stat(f"/proc/{child}/ns/mnt").st_ino
                == os.stat("/proc/self/ns/mnt").st_ino
            ):
                time.sleep(0.005)
                continue
            for limit, value in (
                (resource.RLIMIT_NPROC, 128),
                (resource.RLIMIT_NOFILE, 256),
                (resource.RLIMIT_AS, 2048 * MIB),
                (resource.RLIMIT_CPU, 90),
                (resource.RLIMIT_FSIZE, 256 * MIB),
                (resource.RLIMIT_CORE, 0),
            ):
                _, hard = resource.prlimit(child, limit)
                cap = value if hard == resource.RLIM_INFINITY else min(hard, value)
                resource.prlimit(child, limit, (cap, cap))
            os.sched_setaffinity(child, sorted(os.sched_getaffinity(child))[:2])
            yield fd
            return
        finally:
            os.close(fd)
    raise Refusal(Code.UNAVAILABLE, "Cannot open the private sandbox volume")


@contextmanager
def run(
    engine: Installation,
    inputs: Path | None = None,
    count: int = 0,
    *,
    project: bool = False,
    slots: int = 1,
) -> Generator[int, None, None]:
    if os.getuid() == 0 or os.geteuid() == 0:
        raise Refusal(
            Code.UNAVAILABLE, "Run the slicing adapter without root privileges"
        )
    with ExitStack() as stack:
        read_end, status = os.pipe()
        reader = stack.enter_context(os.fdopen(read_end, "rb"))
        writer = stack.enter_context(os.fdopen(status, "wb"))
        block, release_end = os.pipe()
        barrier = stack.enter_context(os.fdopen(block, "rb"))
        release = stack.enter_context(os.fdopen(release_end, "wb"))
        stdout = (
            stack.enter_context(os.fdopen(os.memfd_create("orca-help"), "w+b"))
            if inputs is None
            else subprocess.DEVNULL
        )
        try:
            proc = subprocess.Popen(
                _command(
                    engine, status, block, inputs, count, project=project, slots=slots
                ),
                env={},
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                pass_fds=(status, block, engine.binary.fileno()),
            )
        except OSError as exc:
            raise Refusal(
                Code.UNAVAILABLE, "Install Bubblewrap to isolate OrcaSlicer"
            ) from exc
        try:
            writer.close()
            barrier.close()
            directory = stack.enter_context(_output_volume(reader, proc))
            release.write(b"1")
            release.close()
            code = proc.wait(timeout=90 if inputs is not None else 10)
        except subprocess.TimeoutExpired as exc:
            raise Refusal(
                Code.TIMEOUT, "The slicing engine exceeded its time limit"
            ) from exc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if not isinstance(stdout, int):
            stdout.seek(0)
            if (
                code != 0
                or stdout.readline(100).strip() != f"{ENGINE}-{VERSION}:".encode()
            ):
                raise Refusal(
                    Code.UNAVAILABLE,
                    "Check the installed OrcaSlicer version and runtime libraries",
                )
        elif code != 0:
            raise engine_failure(directory)
        yield directory
