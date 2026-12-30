"""Run a focused test from a process that already imported the application.

    python scripts/warm_pytest.py run -- tests/unit/core/test_body_limit.py -q
    python scripts/warm_pytest.py stop

Importing the application costs several seconds, more than most test files. The first
run of a checkout is an ordinary one and leaves a server behind, which imports
`app.main` and then waits. Later runs are forks of it, so each starts with untouched
modules and an empty database, as a new process would.

The server never answers with old code. Before each run it compares every file of the
application, and every other file of the checkout it opened while importing, with what
it loaded. After a change it starts over, and the run waits for that. Whenever the
server cannot serve a run, the run is an ordinary `uv run pytest`. A run of more than
one file waits for its turn on the host, which `scripts/heavy.py` gives.

`./scripts/test.sh` uses this for a single test file outside CI. Set
`PRINTSTASH_TEST_WARM=0` to turn it off. A server takes about 300 MB and leaves after ten
minutes without a run.
"""

from __future__ import annotations

import array
import atexit
import gc
import hashlib
import json
import os
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

BACKEND = Path(__file__).resolve().parents[1]
HEAVY = BACKEND.parent / "scripts" / "heavy.py"
TIERS = ("unit", "integration", "contract", "e2e")
SWITCH = "PRINTSTASH_TEST_WARM"
ASSIGNED_ROOT = "PRINTSTASH_TEST_STORAGE_ROOT"
IDLE_SECONDS = float(os.environ.get("PRINTSTASH_TEST_WARM_IDLE", "600"))
POLL_SECONDS = 1.5
KILL_SECONDS = 5
NEEDED_MEMORY_KB = 2_000_000

OWN_PROCESS = ("-n", "--numprocesses", "--cov", "--testmon", "--pdb", "--trace")
"""Options that need other processes, a tracer from the start or the terminal."""

READ_AT_IMPORT = (
    "VAULT_",
    "PRINTSTASH_",
    "PYTHON",
    "HYPOTHESIS",
    "LD_",
    "LC_",
    "LANG",
    "TZ",
    "HOME",
    "OPENBLAS_",
    "OMP_",
)
"""Variables an import may read. A run with other values gets its own process."""

ALREADY_LOADED = (
    "-W",
    "ignore:Module already imported:pytest.PytestAssertRewriteWarning",
)
"""The application imports `anyio` before pytest asks to rewrite its plugin."""

Fingerprint = dict[str, tuple[int, int, int] | None]


def address(backend: Path = BACKEND) -> Path:
    """The socket of a checkout, in a directory only its user can enter."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    name = hashlib.sha256(str(backend).encode()).hexdigest()[:16]
    return cache / "printstash" / "warm" / f"{name}.sock"


@contextmanager
def _reachable(path: Path) -> Iterator[str]:
    """A short name for a socket: the kernel refuses one over 107 bytes."""
    directory = os.open(path.parent, os.O_PATH | os.O_DIRECTORY)
    try:
        yield f"/proc/self/fd/{directory}/{path.name}"
    finally:
        os.close(directory)


def signature(environment: dict[str, str]) -> dict[str, str]:
    return {
        name: value
        for name, value in environment.items()
        if name.startswith(READ_AT_IMPORT) and name != ASSIGNED_ROOT
    }


def selected(arguments: list[str]) -> set[Path]:
    """The files and directories a run names."""
    named = (argument.partition("::")[0] for argument in arguments)
    return {
        Path(name).resolve()
        for name in named
        if name and not name.startswith("-") and Path(name).exists()
    }


def one_file(arguments: list[str]) -> bool:
    paths = selected(arguments)
    return len(paths) == 1 and all(path.is_file() for path in paths)


def eligible(arguments: list[str], environment: dict[str, str]) -> bool:
    """One test file of a tier that shares a process, and nothing that needs its own."""
    if environment.get("CI") or environment.get(SWITCH) == "0":
        return False
    if any(
        argument.startswith(OWN_PROCESS) and argument not in ("-n", "auto")
        for argument in arguments
    ):
        return False
    if any(
        option == "-n" and count not in ("0", "auto")
        for option, count in zip(arguments, arguments[1:], strict=False)
    ):
        return False
    tiers = [BACKEND / "tests" / tier for tier in TIERS]
    return one_file(arguments) and all(
        any(path.is_relative_to(tier) for tier in tiers) for path in selected(arguments)
    )


def _stat(path: str | Path) -> tuple[int, int, int] | None:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino


def _sources() -> list[Path]:
    return [BACKEND / "app", *sorted((BACKEND / "packages").glob("*/src"))]


def _declared() -> str:
    """The dependencies the checkout asks for."""
    names = ("uv.lock", "pyproject.toml")
    return json.dumps([_stat(BACKEND / name) for name in names])


def _installed() -> Fingerprint:
    packages = (BACKEND / ".venv" / "lib").glob("python*/site-packages")
    return {str(path): _stat(path) for path in packages}


def fingerprint(opened: set[str]) -> Fingerprint:
    seen: Fingerprint = {str(BACKEND / ".env"): _stat(BACKEND / ".env")}
    for source in _sources():
        for directory, folders, files in os.walk(source):
            folders[:] = [name for name in folders if name != "__pycache__"]
            for name in files:
                path = os.path.join(directory, name)
                seen[path] = _stat(path)
    for path in opened:
        seen[path] = _stat(path)
    return seen


def _load(environment: dict[str, str]) -> tuple[Fingerprint, Fingerprint]:
    """Import the application, and name every file its state came from."""
    opened: set[str] = set()
    watching = True
    checkout = f"{BACKEND.parent}{os.sep}"

    def watch(event: str, arguments: tuple) -> None:
        if not watching or event != "open" or not isinstance(arguments[0], str):
            return
        path = os.path.abspath(arguments[0])
        if path.startswith(checkout) and not any(
            part in path for part in ("/__pycache__/", "/.venv/", "/tests/_data/")
        ):
            opened.add(path)

    sys.addaudithook(watch)
    installed, before = _installed(), fingerprint(set())
    sys.path.insert(0, str(BACKEND))
    import pytest  # noqa: F401 - loaded for the forks

    import app.main  # noqa: F401 - loaded for the forks

    watching = False
    after = fingerprint(opened)
    if any(after[path] != before[path] for path in before.keys() & after.keys()):
        _start_over(environment)
    if before.keys() - after.keys() or installed != _installed():
        _start_over(environment)
    return after, installed


_LISTENER = "PRINTSTASH_TEST_WARM_LISTENER"
_DECLARED = "PRINTSTASH_TEST_WARM_DECLARED"
"""The dependencies that the last `uv run` installed. Only another one may change them."""


def _start_over(environment: dict[str, str]) -> NoReturn:
    """Become a new server. Runs that wait on the listener are served by it."""
    kept = {
        name: os.environ[name] for name in (_LISTENER, _DECLARED) if name in os.environ
    }
    environment = {**environment, **kept}
    os.execve(sys.executable, [sys.executable, __file__, "serve"], environment)


def _threads() -> int:
    return len(os.listdir("/proc/self/task"))


def _receive(connection: socket.socket) -> tuple[dict, list[int]]:
    descriptors = array.array("i")
    space = socket.CMSG_SPACE(3 * descriptors.itemsize)
    received, ancillary, _, _ = connection.recvmsg(1 << 20, space)
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            descriptors.frombytes(data[: len(data) - len(data) % descriptors.itemsize])
    while not received.endswith(b"\n"):
        more = connection.recv(1 << 20)
        if not more:
            raise ConnectionError("the client left")
        received += more
    return json.loads(received), list(descriptors)


def _send(connection: socket.socket, answer: dict) -> None:
    try:
        connection.sendall(json.dumps(answer).encode() + b"\n")
    except OSError:
        pass


def _become_the_run(request: dict, descriptors: list[int], root: Path) -> NoReturn:
    """In the fork: take the place of `uv run pytest`.

    It ends as an interpreter does, except that nothing takes the modules apart.
    """
    import tempfile

    os.setpgid(0, 0)
    for target, descriptor in enumerate(descriptors):
        os.dup2(descriptor, target)
        os.close(descriptor)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGCHLD):
        signal.signal(number, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    scripts = BACKEND / ".venv" / "bin"
    os.environ.clear()
    os.environ.update(request["environment"])
    os.environ["VIRTUAL_ENV"] = str(scripts.parent)
    os.environ["PATH"] = f"{scripts}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
    os.environ[ASSIGNED_ROOT] = str(root)
    tempfile.tempdir = None
    os.chdir(request["directory"])
    sys.path[:] = [str(scripts), *(p for p in sys.path[2:] if p != str(scripts))]
    sys.argv = [str(scripts / "pytest"), *request["arguments"]]
    for name in [name for name in sys.modules if name.partition(".")[0] == "tests"]:
        del sys.modules[name]
    import pytest

    status = int(pytest.main([*ALREADY_LOADED, *request["arguments"]]))
    threading._shutdown()
    atexit._run_exitfuncs()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)


def _end(child: int, number: signal.Signals) -> None:
    for kill in (os.killpg, os.kill):
        try:
            kill(child, number)
            return
        except ProcessLookupError:
            continue


def _supervise(child: int, connection: socket.socket, listener: socket.socket) -> None:
    """Report the end of a run, and end it when its client leaves."""
    ended = os.pidfd_open(child)
    deadline: float | None = None
    with selectors.DefaultSelector() as events:
        events.register(ended, selectors.EVENT_READ)
        events.register(connection, selectors.EVENT_READ)
        events.register(listener, selectors.EVENT_READ)
        while True:
            wait = None if deadline is None else max(0, deadline - time.monotonic())
            ready = {key.fileobj for key, _ in events.select(wait)}
            if ended in ready:
                break
            if listener in ready:
                other, _ = listener.accept()
                _send(other, {"refused": "another run is in progress"})
                other.close()
            if connection in ready and not connection.recv(4096):
                events.unregister(connection)
                _end(child, signal.SIGTERM)
                deadline = time.monotonic() + KILL_SECONDS
            if deadline is not None and time.monotonic() >= deadline:
                _end(child, signal.SIGKILL)
                deadline = None
    os.close(ended)
    try:
        os.killpg(child, signal.SIGKILL)
    except ProcessLookupError:
        pass
    _, status = os.waitpid(child, 0)
    _send(connection, {"status": os.waitstatus_to_exitcode(status)})


def _listener() -> socket.socket:
    if inherited := os.environ.get(_LISTENER):
        return socket.socket(fileno=int(inherited))
    path = address()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with _reachable(path) as name:
        listener.bind(name)
    path.chmod(0o600)
    listener.listen(8)
    listener.set_inheritable(True)
    os.environ[_LISTENER] = str(listener.fileno())
    return listener


def _refuse_waiting(listener: socket.socket, reason: str) -> None:
    listener.setblocking(False)
    while True:
        try:
            connection, _ = listener.accept()
        except BlockingIOError:
            return
        _send(connection, {"refused": reason})
        connection.close()


def serve() -> int:
    listener = _listener()
    mine = os.stat(address()).st_ino
    environment = dict(os.environ)
    environment.pop(_LISTENER)
    declared = environment.pop(_DECLARED, None) or _declared()
    given = signature(environment)
    root = BACKEND / "tests" / "_data" / f"warm-{os.getpid()}"
    shutil.rmtree(root, ignore_errors=True)
    server = os.getpid()
    reason = "the server left"
    try:
        sys.path.insert(0, str(BACKEND))
        from tests._storage_root import isolate_settings

        isolate_settings(os.environ, root)
        loaded, installed = _load(environment)
        if _threads() != 1:
            reason = "the application starts threads while it is imported"
            return 1
        gc.collect()
        gc.freeze()
        last_run = time.monotonic()
        changed: Fingerprint | None = None
        listener.settimeout(POLL_SECONDS)
        while time.monotonic() - last_run < IDLE_SECONDS:
            try:
                socket_now = os.stat(address()).st_ino
            except OSError:
                return 0
            if socket_now != mine:
                return 0
            waiting = bool(_wait(listener, POLL_SECONDS))
            now = fingerprint(set(loaded))
            if _declared() != declared or _installed() != installed:
                reason = "the dependencies changed"
                return 0
            if now != loaded:
                if waiting or now == changed:
                    _start_over(environment)
                changed = now
                continue
            changed = None
            if not waiting:
                continue
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(KILL_SECONDS)
                try:
                    request, descriptors = _receive(connection)
                except OSError, ValueError:
                    continue
                connection.settimeout(None)
                if request.get("stop"):
                    return 0
                if request["signature"] != given or len(descriptors) != 3:
                    _send(connection, {"refused": "the environment differs"})
                    for descriptor in descriptors:
                        os.close(descriptor)
                    continue
                child = os.fork()
                if child == 0:
                    listener.close()
                    connection.close()
                    _become_the_run(request, descriptors, root)
                for descriptor in descriptors:
                    os.close(descriptor)
                _send(connection, {"pid": child})
                _supervise(child, connection, listener)
                shutil.rmtree(root, ignore_errors=True)
                last_run = time.monotonic()
        return 0
    except Exception as error:
        reason = f"the application does not import: {error!r}"
        if os.getpid() != server:
            raise
        return 1
    finally:
        if os.getpid() == server:
            try:
                if os.stat(address()).st_ino == mine:
                    address().unlink()
            except OSError:
                pass
            _refuse_waiting(listener, reason)
            shutil.rmtree(root, ignore_errors=True)


def _wait(listener: socket.socket, seconds: float) -> list:
    with selectors.DefaultSelector() as events:
        events.register(listener, selectors.EVENT_READ)
        return events.select(seconds)


def _available_memory_kb() -> int:
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return 0


def _leave_a_server_behind() -> None:
    """Start the next run's server, which loads once this process has ended."""
    if _available_memory_kb() < NEEDED_MEMORY_KB:
        return
    subprocess.Popen(
        [sys.executable, __file__, "serve", "--after", str(os.getpid())],
        cwd=BACKEND,
        env={**os.environ, _DECLARED: _declared()},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _connect() -> socket.socket | None:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with _reachable(address()) as name:
            connection.connect(name)
    except OSError:
        connection.close()
        return None
    return connection


def _answers(connection: socket.socket):
    with connection.makefile("rb") as lines:
        for line in lines:
            yield json.loads(line)


def _run_warm(connection: socket.socket, arguments: list[str]) -> int | None:
    """The exit status of a run the server took, or None when it took none."""
    request = {
        "arguments": arguments,
        "environment": dict(os.environ),
        "signature": signature(dict(os.environ)),
        "directory": os.getcwd(),
    }
    encoded = json.dumps(request).encode() + b"\n"
    rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [0, 1, 2]))]
    child: int | None = None

    def forward(number: int, _frame: object) -> None:
        if child is not None:
            _end(child, signal.Signals(number))
        else:
            raise KeyboardInterrupt

    try:
        sent = connection.sendmsg([encoded], rights)
        connection.sendall(encoded[sent:])
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, forward)
        for answer in _answers(connection):
            if "refused" in answer:
                return None
            if "pid" in answer:
                child = answer["pid"]
            if "status" in answer:
                status = answer["status"]
                return status if status >= 0 else 128 - status
    except OSError:
        pass
    finally:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, signal.SIG_DFL)
    if child is None:
        return None
    print("The warm test server ended during the run.", file=sys.stderr)
    return 1


def run(arguments: list[str]) -> int:
    if eligible(arguments, dict(os.environ)):
        connection = _connect()
        if connection is None:
            _leave_a_server_behind()
        else:
            with connection:
                status = _run_warm(connection, arguments)
            if status is not None:
                return status
    turn = [] if one_file(arguments) else [sys.executable, str(HEAVY), "--"]
    command = [*turn, "uv", "run", "pytest", *arguments]
    os.execvp(command[0], command)


def stop() -> int:
    connection = _connect()
    if connection is not None:
        with connection:
            _send(connection, {"stop": True})
            connection.recv(1)
    return 0


def main(arguments: list[str]) -> int:
    match arguments:
        case ["run", "--", *rest]:
            return run(rest)
        case ["serve", "--after", pid]:
            while Path(f"/proc/{int(pid)}").exists():
                time.sleep(0.2)
            _start_over(dict(os.environ))
        case ["serve"]:
            return serve()
        case ["stop"]:
            return stop()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
