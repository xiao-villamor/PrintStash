"""Handle one systemd-accepted Unix connection under a dedicated unprivileged user."""

import argparse
import os
import select
import signal
import socket
import stat
import struct
import subprocess
import tempfile
from pathlib import Path

from . import wire
from .cli import Operation
from .files import MAX_REPLY

_RUNNER = Path(__file__).resolve().parents[1] / "printstash-orca"
_CREDENTIALS = struct.Struct("iII")


def _timeout(signum: int, frame: object) -> None:
    raise TimeoutError("The host operation exceeded its deadline")


def _run(
    connection: socket.socket, config: Path, work: Path, operation: Operation
) -> tuple[int, bytes]:
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(work),
        "TMPDIR": str(work),
        "LANG": "C.UTF-8",
    }
    with tempfile.TemporaryFile(dir=work) as reply:
        process = subprocess.Popen(
            [_RUNNER, "--config", config, operation.value],
            cwd=work,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=reply,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            descriptor = os.pidfd_open(process.pid)
            try:
                ready, _, _ = select.select([connection, descriptor], [], [], 125)
            finally:
                os.close(descriptor)
            if connection in ready or descriptor not in ready:
                raise ConnectionError("Cancelled or unexpected input")
            status = process.wait(timeout=2)
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
        reply.seek(0)
        return status, reply.read(MAX_REPLY + 1)


def _serve(connection: socket.socket, uid: int, config: Path, spool: Path) -> None:
    if connection.family != socket.AF_UNIX or connection.type != socket.SOCK_STREAM:
        raise ValueError("Expected an accepted local socket")
    credentials = connection.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size
    )
    _, peer, _ = _CREDENTIALS.unpack(credentials)
    if os.geteuid() == 0 or peer != uid:
        raise PermissionError("Untrusted service or client identity")
    info = spool.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("Expected a private host staging directory")
    connection.settimeout(10)
    with tempfile.TemporaryDirectory(dir=spool) as directory:
        work = Path(directory)
        operation = wire.receive_request(connection, work)
        status, reply = _run(connection, config, work, operation)
        wire.send_result(connection, operation, status, reply, work)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--spool", type=Path, required=True)
    args = parser.parse_args()
    if not args.config.is_absolute() or not args.spool.is_absolute():
        parser.error("Choose absolute configuration and staging paths")
    os.umask(0o077)
    signal.signal(signal.SIGALRM, _timeout)
    signal.alarm(135)
    try:
        with socket.socket(fileno=0) as connection:
            _serve(connection, args.uid, args.config, args.spool)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 1
    return 0
