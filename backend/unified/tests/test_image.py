"""Exercise the shipped container, including real nginx and startup migrations.

`scripts/test-unified-image.sh` runs several cases at once. Every case owns disposable
containers and a volume; no developer data is used.
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import time
import unittest
import urllib.error
import urllib.request
import uuid

GATEWAY = "/usr/local/bin/go2rtc"
CAMERA_ID = "10002"
JPEG = b"\xff\xd8\xff"
ADMIN = {"username": "image-admin", "password": "image-test-password-1"}


def docker(*args: str, timeout: int = 90) -> str:
    try:
        return subprocess.check_output(
            ["docker", *args], stderr=subprocess.STDOUT, text=True, timeout=timeout
        ).strip()
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"docker {args[0]} failed: {error.output}") from error


class TestUnifiedImage(unittest.TestCase):
    def setUp(self) -> None:
        self.image = os.environ.get("PRINTSTASH_TEST_IMAGE", "printstash:local")
        self.volume = docker("volume", "create", f"unified-test-{uuid.uuid4().hex}")
        self.addCleanup(docker, "volume", "rm", self.volume)

    def start(
        self, *environment: str, ready: bool = True, run_options: tuple[str, ...] = ()
    ) -> str:
        options = [item for value in environment for item in ("-e", value)]
        container = docker(
            "run",
            "-d",
            "-p",
            "127.0.0.1::3000",
            "-v",
            f"{self.volume}:/data",
            *run_options,
            *options,
            self.image,
        )
        self.addCleanup(docker, "rm", "-f", container)
        if ready:
            try:
                port = docker("port", container, "3000/tcp").rsplit(":", 1)[1]
            except RuntimeError as error:
                self.fail(f"{error}\n{docker('logs', container)}")
            self.url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        self.url + "/api/v1/health", timeout=2
                    ) as response:
                        if response.status == 200:
                            return container
                except urllib.error.URLError, OSError, http.client.HTTPException:
                    pass
                if docker("inspect", "-f", "{{.State.Running}}", container) != "true":
                    break
                time.sleep(0.5)
            self.fail(docker("logs", container))
        return container

    def request(
        self, path: str, body: dict, *, token: str | None = None, raw: bool = False
    ):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self.url + path, json.dumps(body).encode(), headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
        return data if raw else json.loads(data)

    def test_serves_the_application_on_one_port(self) -> None:
        self.start()

        with urllib.request.urlopen(self.url, timeout=5) as response:
            html = response.read().decode()
        with urllib.request.urlopen(self.url + "/api/v1/health", timeout=5) as response:
            health = json.load(response)

        self.assertIn('<div id="root">', html)
        self.assertEqual(health["status"], "ok")

    def test_retains_database_state_across_replacement(self) -> None:
        container = self.start()
        docker(
            "exec",
            container,
            "/app/.venv/bin/python",
            "-c",
            "import sqlite3; c=sqlite3.connect('/data/db/printstash.sqlite'); "
            "assert c.execute('SELECT version_num FROM alembic_version').fetchone(); "
            "c.execute('PRAGMA user_version=42'); c.close()",
        )
        docker("stop", "-t", "60", container)

        replacement = self.start()
        version = docker(
            "exec",
            replacement,
            "/app/.venv/bin/python",
            "-c",
            "import sqlite3; "
            "print(sqlite3.connect('/data/db/printstash.sqlite')"
            ".execute('PRAGMA user_version').fetchone()[0])",
        )

        self.assertEqual(version, "42")

    def test_runs_services_as_the_configured_identity(self) -> None:
        container = self.start("PUID=12345", "PGID=12345")

        processes = docker("top", container, "-eo", "pid,uid,gid,args").splitlines()
        services = [
            line.split(maxsplit=3)
            for line in processes
            if "nginx:" in line or "uvicorn app.main:app" in line
        ]

        self.assertGreaterEqual(len(services), 2)
        self.assertEqual({(p[1], p[2]) for p in services}, {("12345", "12345")})

    def test_runs_the_camera_gateway_as_its_own_identity(self) -> None:
        container = self.start("PUID=12345", "PGID=12345")

        processes = docker("top", container, "-eo", "pid,uid,gid,args").splitlines()
        (gateway,) = [line.split(maxsplit=3) for line in processes if GATEWAY in line]

        self.assertEqual((gateway[1], gateway[2]), (CAMERA_ID, CAMERA_ID))

    def test_keeps_the_camera_gateway_out_of_the_data(self) -> None:
        container = self.start()

        # Every file in the volume, including the database, stays out of reach.
        result = subprocess.run(
            [
                "docker",
                "exec",
                "--user",
                f"{CAMERA_ID}:{CAMERA_ID}",
                container,
                "cat",
                "/data/db/printstash.sqlite",
            ],
            capture_output=True,
            timeout=30,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Permission denied", result.stderr)

    def test_listens_beyond_loopback_only_on_the_web_port(self) -> None:
        container = self.start()

        listeners = docker(
            "exec",
            container,
            "/app/.venv/bin/python",
            "-c",
            "import pathlib; print('\\n'.join("
            "f.split()[1] for name in ('tcp', 'tcp6') "
            "for f in pathlib.Path('/proc/net', name).read_text().splitlines()[1:] "
            "if f.split()[3] == '0A'))",
        ).split()
        public = {
            int(port, 16)
            for address, port in (listener.split(":") for listener in listeners)
            if address not in {"0100007F", "00000000000000000000000001000000"}
        }

        self.assertEqual(public, {3000})

    def test_serves_a_transcoded_camera_frame_through_the_bundled_gateway(
        self,
    ) -> None:
        # An H.264 stream on the Docker LAN stands in for an RTSP camera: only
        # the bundled FFmpeg can turn it into the JPEG the API returns. MPEG-TS
        # needs no seeking, which the fixture's plain HTTP server cannot serve.
        camera = docker(
            "run",
            "-d",
            "--entrypoint",
            "sh",
            self.image,
            "-c",
            "mkdir /tmp/www && ffmpeg -loglevel error -f lavfi "
            "-i testsrc=size=320x240:rate=10 -t 30 -c:v libx264 -pix_fmt yuv420p "
            "-f mpegts /tmp/www/clip.ts && cd /tmp/www && exec python3 -m http.server 8080",
        )
        self.addCleanup(docker, "rm", "-f", camera)
        address = docker(
            "inspect",
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            camera,
        )
        self.start(
            "VAULT_SETUP_MODE=environment",
            f"VAULT_SETUP_ADMIN_USERNAME={ADMIN['username']}",
            f"VAULT_SETUP_ADMIN_PASSWORD={ADMIN['password']}",
        )
        token = self.request("/api/v1/auth/login", ADMIN)["access_token"]
        printer = self.request(
            "/api/v1/printers",
            {"name": "Image camera", "moonraker_url": "http://192.168.10.9:7125"},
            token=token,
        )
        source = {
            "kind": "gateway",
            "url": f"ffmpeg:http://{address}:8080/clip.ts",
            "transcode": "mjpeg",
        }

        deadline = time.monotonic() + 60
        while True:
            try:
                frame = self.request(
                    f"/api/v1/printers/{printer['id']}/cameras/test",
                    source,
                    token=token,
                    raw=True,
                )
                break
            except urllib.error.HTTPError as error:
                # The clip may still be encoding when the first test runs.
                error.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

        self.assertTrue(frame.startswith(JPEG))

    def test_runs_the_api_in_the_group_owning_a_mapped_gpu(self) -> None:
        # Unraid maps /dev/dri as a path; its nodes belong to the host's render
        # group, which the unprivileged identity must hold to open them. A
        # volume stands in for the device directory: no runner has a GPU.
        gpu = docker("volume", "create", f"unified-gpu-{uuid.uuid4().hex}")
        self.addCleanup(docker, "volume", "rm", gpu)
        docker(
            "run",
            "--rm",
            "-v",
            f"{gpu}:/gpu",
            "--entrypoint",
            "sh",
            self.image,
            "-c",
            "touch /gpu/renderD128 && chgrp 4343 /gpu/renderD128",
        )
        container = self.start(
            "PUID=12345", "PGID=12345", run_options=("-v", f"{gpu}:/dev/dri:ro")
        )

        processes = docker("top", container, "-eo", "pid,supgid,args").splitlines()
        (api,) = [
            line.split(maxsplit=2)
            for line in processes
            if "uvicorn app.main:app" in line
        ]

        self.assertIn("4343", api[1].split(","))

    def test_backs_up_with_rustic_as_the_configured_identity(self) -> None:
        container = self.start("PUID=12345", "PGID=23456")

        restored = docker(
            "exec",
            "--user",
            "12345:23456",
            "-e",
            "HOME=/tmp",
            "-e",
            "RUSTIC_PASSWORD=image-test-password-1",
            container,
            "sh",
            "-ec",
            "work=$(mktemp -d /data/staging/rustic-XXXXXX); cd $work; "
            "mkdir source; printf 'image bytes' > source/member; "
            "export RUSTIC_REPOSITORY=$work/repository; "
            "for step in init \"backup $work/source\" 'check --read-data'; do "
            "rustic --no-cache $step > log 2>&1 || { cat log; exit 1; }; done; "
            "rustic --no-cache dump latest:$work/source/member 2> log",
        )

        self.assertEqual(restored, "image bytes")

    def test_serves_spa_deep_links(self) -> None:
        self.start()

        with urllib.request.urlopen(self.url + "/settings", timeout=5) as response:
            html = response.read().decode()

        self.assertIn('<div id="root">', html)

    def test_returns_404_for_missing_assets(self) -> None:
        self.start()

        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(self.url + "/assets/missing.js", timeout=5)

        self.assertEqual(error.exception.code, 404)
        error.exception.close()

    def test_shuts_down_on_stop(self) -> None:
        container = self.start()

        docker("stop", "-t", "60", container)

        self.assertEqual(docker("wait", container), "0")

    def test_exits_when_a_service_exits(self) -> None:
        executables = {"api": "/app/.venv/bin/uvicorn", "gateway": GATEWAY}
        for service in ("api", "nginx", "gateway"):
            with self.subTest(service=service):
                container = self.start()

                docker(
                    "exec",
                    "-e",
                    f"SERVICE={service}",
                    "-e",
                    f"EXECUTABLE={executables.get(service, '')}",
                    container,
                    "/app/.venv/bin/python",
                    "-c",
                    "import os, pathlib, signal; "
                    "pid = int(pathlib.Path('/tmp/printstash-nginx.pid').read_text()) "
                    "if os.environ['SERVICE'] == 'nginx' else next("
                    "int(p.name) for p in pathlib.Path('/proc').iterdir() "
                    "if p.name.isdigit() and p.joinpath('cmdline').exists() "
                    "and os.environ['EXECUTABLE'].encode() in "
                    "p.joinpath('cmdline').read_bytes().split(b'\\x00')); "
                    "os.kill(pid, signal.SIGKILL)",
                )

                self.assertNotEqual(docker("wait", container, timeout=70), "0")

    def test_rejects_invalid_startup_configuration(self) -> None:
        for setting in (
            "NGINX_CLIENT_MAX_BODY_SIZE=invalid",
            "PUID=0",
            "VAULT_DB_URL=sqlite:////proc/unwritable/printstash.sqlite",
        ):
            with self.subTest(setting=setting):
                container = self.start(setting, ready=False)

                status = docker("wait", container, timeout=60)

                self.assertNotEqual(status, "0", docker("logs", container))
