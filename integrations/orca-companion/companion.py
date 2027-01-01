"""Own a private Unix listener and an optional outbound SSH session."""

import argparse
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

SERVICE = (
    Path(__file__).resolve().parents[1] / "orca-engine" / "printstash-orca-service"
)
_DESTINATION = re.compile(
    r"[A-Za-z_][A-Za-z0-9._-]{0,62}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
)


@dataclass(frozen=True)
class Options:
    config: Path
    endpoint: Path
    tunnel: tuple[str, ...] | None


def _socket_path(value: str) -> Path:
    path = Path(value)
    if (
        not re.fullmatch(r"/[A-Za-z0-9_./-]{1,106}", value)
        or str(path) != value
        or value.startswith("//")
        or ".." in path.parts
    ):
        raise ValueError("Choose an absolute Unix socket path of at most 107 bytes")
    return path


def _file(path: Path, *, private: bool = False) -> Path:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (0, os.geteuid())
        or info.st_mode & (0o077 if private else 0o022)
        or path.resolve(strict=True) != path
        or not os.access(path, os.R_OK)
    ):
        raise ValueError(f"Expected a protected absolute file path: {path}")
    return path


def _tunnel(args: argparse.Namespace, endpoint: Path) -> tuple[str, ...] | None:
    options = (args.ssh, args.remote_socket, args.port, args.identity, args.known_hosts)
    if all(value is None for value in options):
        return None
    if not args.remote_socket or not _DESTINATION.fullmatch(args.ssh or ""):
        raise ValueError("Supply both --ssh user@host and --remote-socket /path")
    remote = _socket_path(args.remote_socket)
    port = args.port if args.port is not None else 22
    if not 1 <= port <= 65535:
        raise ValueError("The SSH port must be between 1 and 65535")
    flags = [
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "GlobalKnownHostsFile=/dev/null",
        "UpdateHostKeys=no",
        "PreferredAuthentications=publickey",
        "IdentitiesOnly=yes",
        "ForwardAgent=no",
        "ForwardX11=no",
        "ControlPath=none",
        "PermitLocalCommand=no",
        "ExitOnForwardFailure=yes",
        "ConnectTimeout=10",
        "ServerAliveInterval=15",
        "ServerAliveCountMax=2",
    ]
    command = ["/usr/bin/ssh", "-N", "-T", "-F", "/dev/null", "-p", str(port)]
    for path in (args.identity, args.known_hosts):
        if path is not None and not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)):
            raise ValueError("Use literal absolute SSH file paths")
    if args.identity is not None:
        command.extend(("-i", str(_file(args.identity, private=True))))
    if args.known_hosts is not None:
        flags.append(f"UserKnownHostsFile={_file(args.known_hosts)}")
    for flag in flags:
        command.extend(("-o", flag))
    command.extend(("-R", f"{remote}:{endpoint}", args.ssh))
    return tuple(command)


def parse_args(argv: list[str] | None = None) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--config", type=Path, required=True, help="Local approved engine configuration"
    )
    parser.add_argument(
        "--socket", required=True, help="New Unix socket in a private desktop directory"
    )
    parser.add_argument(
        "--ssh", metavar="USER@HOST", help="Initiate a reverse Unix socket tunnel"
    )
    parser.add_argument(
        "--remote-socket", help="New Unix socket on the PrintStash host"
    )
    parser.add_argument("--port", type=int, help="SSH port, default 22")
    parser.add_argument("--identity", type=Path, help="Local SSH identity file")
    parser.add_argument("--known-hosts", type=Path, help="Existing verified host keys")
    args = parser.parse_args(argv)
    try:
        if os.geteuid() == 0:
            raise ValueError("Run as the desktop user")
        endpoint = _socket_path(args.socket)
        parent = endpoint.parent
        info = parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or parent.resolve(strict=True) != parent
        ):
            raise ValueError(
                "Use a private desktop directory owned by this user (0700)"
            )
        return Options(_file(args.config), endpoint, _tunnel(args, endpoint))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


@contextmanager
def _listener(endpoint: Path) -> Iterator[socket.socket]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        mask = os.umask(0o177)
        try:
            listener.bind(str(endpoint))
        finally:
            os.umask(mask)
        owned = endpoint.lstat()
        try:
            listener.listen(4)
            listener.settimeout(0.2)
            yield listener
        finally:
            with suppress(FileNotFoundError):
                current = endpoint.lstat()
                if stat.S_ISSOCK(current.st_mode) and os.path.samestat(owned, current):
                    endpoint.unlink()


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def _forward(command: tuple[str, ...] | None) -> Iterator[subprocess.Popen | None]:
    if command is None:
        yield None
        return
    environment = {
        key: os.environ[key] for key in ("HOME", "SSH_AUTH_SOCK") if key in os.environ
    }
    environment.update(PATH="/usr/bin:/bin", LANG="C.UTF-8")
    tunnel = subprocess.Popen(
        command,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield tunnel
    finally:
        _stop(tunnel)


def _request(
    connection: socket.socket, config: Path, spool: str, active: Callable[[], bool]
) -> None:
    process = subprocess.Popen(
        [SERVICE, "--config", config, "--uid", str(os.geteuid()), "--spool", spool],
        stdin=connection,
        stdout=subprocess.DEVNULL,
        cwd=spool,
        env={
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": spool,
            "TMPDIR": spool,
        },
        start_new_session=True,
    )
    try:
        while active():
            try:
                process.wait(timeout=0.2)
                return
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.send_signal(signal.SIGALRM)
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=2)
                _stop(process)


def main() -> int:
    options = parse_args()
    os.umask(0o077)
    stopping = False

    def stop(signum: int, frame: object) -> None:
        nonlocal stopping
        stopping = True

    for event in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(event, stop)
    try:
        with (
            _listener(options.endpoint) as listener,
            tempfile.TemporaryDirectory(dir=options.endpoint.parent) as spool,
            _forward(options.tunnel) as tunnel,
        ):

            def active() -> bool:
                return not stopping and (tunnel is None or tunnel.poll() is None)

            print(f"Listening on {options.endpoint}", flush=True)
            while active():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    _request(connection, options.config, spool, active)
            if not stopping:
                print("SSH tunnel closed", file=sys.stderr)
                return 1
    except OSError as exc:
        print(f"Companion stopped: {exc}", file=sys.stderr)
        return 1
    return 0
