"""Run the shipped frontend nginx configuration in front of a test API.

The container reads `frontend/nginx.conf` and `frontend/security-headers.conf`
from the checkout, so a test observes the headers, routing and buffering that
the frontend and all-in-one images ship. NGINX_TEST_IMAGE may select an
already-built frontend image; CI uses the same nginx base image as
frontend/Dockerfile.
"""

import hashlib
import os
import socket
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import httpx

from tests import containers
from tests.paths import REPO_ROOT


@contextmanager
def shipped_frontend(
    upstream: str,
    tmp_path: Path,
    *,
    client_body_temp_path: str = "/tmp/client-body",
    mounts: Sequence[tuple[Path, str]] = (),
) -> Iterator[str]:
    """Yield the origin of nginx proxying the API routes to `upstream`."""
    containers.require_docker("shipped nginx configuration")
    with socket.socket() as socket_:
        socket_.bind(("127.0.0.1", 0))
        port = socket_.getsockname()[1]
    server = (
        (REPO_ROOT / "frontend/nginx.conf")
        .read_text()
        .replace("${NGINX_CLIENT_MAX_BODY_SIZE}", "528m")
        .replace("listen 3000;", f"listen {port};")
        .replace("http://api:8000", upstream)
    )
    configuration_file = tmp_path / "nginx.conf"
    configuration_file.write_text(
        "pid /tmp/nginx.pid; error_log stderr; events {} http { "
        f"client_body_temp_path {client_body_temp_path}; proxy_temp_path /tmp/proxy; "
        "fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; "
        "access_log off; " + server + " }"
    )
    configuration_file.chmod(0o644)
    name = "printstash-nginx-" + hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]
    image = os.environ.get("NGINX_TEST_IMAGE", "nginxinc/nginx-unprivileged:alpine")
    bound = [
        (configuration_file, "/etc/nginx/nginx.conf"),
        (
            REPO_ROOT / "frontend/security-headers.conf",
            "/etc/nginx/security-headers.conf",
        ),
        *mounts,
    ]
    subprocess.run(
        [
            "docker",
            "run",
            "--detach",
            "--name",
            name,
            "--network",
            "host",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m",
            *(
                argument
                for source, target in bound
                for argument in (
                    "--mount",
                    f"type=bind,source={source},target={target},readonly",
                )
            ),
            "--entrypoint",
            "nginx",
            image,
            "-g",
            "daemon off;",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    try:
        origin = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=origin, timeout=5, trust_env=False) as client:
            for _ in range(100):
                try:
                    client.get("/")
                    break
                except httpx.TransportError:
                    time.sleep(0.05)
            else:
                raise AssertionError(
                    subprocess.run(
                        ["docker", "logs", name], capture_output=True, text=True
                    ).stderr
                )
        yield origin
    finally:
        subprocess.run(
            ["docker", "rm", "--force", name], capture_output=True, timeout=20
        )
