"""Keep a private installation across restarts, with one API socket per server."""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

BACKEND = Path(__file__).resolve().parents[2] / "backend"
ENV = os.environ
stopping = False
child = None


def stop(*_):
    global stopping
    if stopping:
        return
    stopping = True
    if child is not None:
        child.terminate()
        signal.alarm(8)


def reap(*_):
    if stopping and child is not None:
        child.kill()


def run(*args, restart=False, **options):
    global child
    if stopping:
        sys.exit(0)
    child = subprocess.Popen(args, cwd=BACKEND, **options)
    if stopping:
        child.terminate()
    output, _ = child.communicate()
    signal.alarm(0)
    status = child.returncode
    child = None
    if stopping:
        sys.exit(0)
    if status and not (restart and status in (-signal.SIGTERM, 143)):
        sys.exit(status if status > 0 else 128 - status)
    return output


def reserve(value):
    if (
        not value.isascii()
        or not value.isdecimal()
        or value.startswith("0")
        or not 1 <= int(value) <= 65535
    ):
        sys.exit("Invalid real suite port")
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", int(value)))
    return sock


def launch(api, root, check_owner, *, delivery):
    allowed = {
        "VAULT_BGCODE_EXECUTABLE",
        "VAULT_CAMERA_GATEWAY_URL",
        "VAULT_JWT_SECRET",
        "VAULT_PRINTER_DISCOVERY_NETWORK",
        "VAULT_SECRETS_KEY",
        "VAULT_RESTART_ENABLED",
        "VAULT_SETUP_MODE",
        "VAULT_ANALYTICS_URL",
        "VAULT_ANALYTICS_TELEMETRY_ENABLED",
    }
    if ENV.get("VAULT_ANALYTICS_URL") == "duckdb:///analytics.duckdb":
        allowed.add("VAULT_ANALYTICS_TELEMETRY_INTERVAL")
    if ENV.get("VAULT_SETUP_MODE") == "environment":
        allowed.update(
            {
                "VAULT_SETUP_ADMIN_USERNAME",
                "VAULT_SETUP_ADMIN_PASSWORD",
                "VAULT_MCP_PUBLIC_URL",
            }
        )
    if ENV.get("PLAYWRIGHT_REAL_AI_SEARCH") == "1":
        allowed.update(
            {
                "VAULT_EMBEDDING_CACHE_DIR",
                "VAULT_EMBEDDING_LOCAL_MODEL_DIR",
                "VAULT_EMBEDDING_DOWNLOAD_ENABLED",
                "VAULT_SEARCH_NATIVE_VECTORS_ENABLED",
            }
        )
    for key in list(ENV):
        if key.upper().startswith("VAULT_") and key not in allowed:
            del ENV[key]
    ENV["VAULT_DATA_ROOT"] = str(root)
    ENV.setdefault("VAULT_PRINTER_DISCOVERY_NETWORK", "off")
    if ENV.get("VAULT_ANALYTICS_URL") != "duckdb:///analytics.duckdb":
        ENV.pop("VAULT_ANALYTICS_URL", None)
    for name in ("files", "thumbs", "staging", "backups"):
        (root / name).mkdir()
    python = (
        [".venv/bin/python"]
        if os.access(BACKEND / ".venv/bin/python", os.X_OK)
        else ["uv", "run", "python"]
    )
    if delivery:
        ENV["PLAYWRIGHT_DELIVERY_DATA_DIR"] = str(root)
        check_owner()
        api.close()
        run(*python, "-m", "tests.fakes.browser_delivery")
        return
    if not ENV.get("VAULT_BGCODE_EXECUTABLE"):
        ENV["VAULT_BGCODE_EXECUTABLE"] = run(
            *python,
            "-m",
            "tests.bgcode_support",
            root / "converter",
            stdout=subprocess.PIPE,
            text=True,
        ).strip()
    check_owner()
    run(*python, "-m", "app.db.migrate")
    port = str(api.getsockname()[1])
    while True:
        with api:
            check_owner()
            run(
                *python,
                __file__,
                "--serve",
                str(api.fileno()),
                restart=True,
                pass_fds=(api.fileno(),),
            )
        api = reserve(port)


def serve(fd):
    sys.path.insert(0, str(BACKEND))
    import uvicorn

    with socket.socket(fileno=fd) as api:
        config = uvicorn.Config(
            "app.main:app", port=api.getsockname()[1], timeout_keep_alive=120
        )
        server = uvicorn.Server(config)
        server.run(sockets=[api])
        if not server.started:
            sys.exit("API startup failed")


def real_ports():
    ports = [ENV.get("PLAYWRIGHT_REAL_API_PORT", "8410")]
    if "PLAYWRIGHT_REAL_PORT" in ENV:
        ports.append(ENV["PLAYWRIGHT_REAL_PORT"])
    extra = ENV.get(
        "PLAYWRIGHT_REAL_EXTRA_PORTS", ENV.get("PLAYWRIGHT_MOCK_PRINTER_PORT", "")
    )
    if extra:
        ports.extend(extra.split(","))
    return ports


def main(*, delivery):
    signal.signal(signal.SIGALRM, reap)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    if os.path.lexists(BACKEND / ".env"):
        sys.exit("Refusing backend/.env for a disposable installation")
    if delivery:
        ports = [
            ENV.get("PLAYWRIGHT_DELIVERY_API_PORT", "8435"),
            ENV.get("PLAYWRIGHT_DELIVERY_PORT", "3335"),
        ]
        raw = ENV.get("PLAYWRIGHT_DELIVERY_DATA_DIR")
    else:
        ports = real_ports()
        raw = ENV.get("PLAYWRIGHT_REAL_DATA_DIR")
    if len(set(ports)) != len(ports):
        sys.exit("Duplicate real suite port")
    with reserve(ports[0]) as api:
        for port in ports[1:]:
            with reserve(port) as probe:
                probe.listen()
        if raw is None:
            raw = f"{tempfile.gettempdir()}/printstash-real-{uuid4()}"
        root = Path(raw)
        if (
            not root.is_absolute()
            or raw != str(root)
            or root.resolve() != root
            or root.parent == Path("/")
            or any(c in raw for c in "\n\r?#")
        ):
            sys.exit("Unsafe real suite directory")
        marker = ".printstash-playwright"
        if any((parent / marker).exists() for parent in root.parents):
            sys.exit("Cannot nest an installation inside another test run")
        root.mkdir(mode=0o700)
        descriptor = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)

        def check_owner():
            if root.resolve() != root or not os.path.samestat(
                os.fstat(descriptor), root.lstat()
            ):
                sys.exit("Real suite directory replaced during run")

        try:
            (root / marker).touch(exist_ok=False)
            launch(api, root, check_owner, delivery=delivery)
        finally:
            try:
                check_owner()
                shutil.rmtree(root)
            finally:
                os.close(descriptor)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(int(sys.argv[2]))
    else:
        main(delivery=sys.argv[1:] == ["--delivery"])
