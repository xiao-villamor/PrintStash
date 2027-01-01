"""The single-container deployment preserves state and supervises its services.

`run.sh` starts as root under tini: it launches the bundled camera gateway as its
own reserved identity, then hands nginx and the API (`app.sh`) to the API
entrypoint, which drops to PUID:PGID. Any process ending must stop the whole
container, so Compose restarts it rather than leaving a half-working app. These
tests exercise the real shell supervisors with stand-in executables; the release
build also boots the final image (`backend/unified/tests`).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from tests.paths import REPO_ROOT

BUNDLED_GATEWAY_URL = "http://127.0.0.1:1984"
CAMERA_ID = "10002"

# A stand-in service. Control files, not the environment, steer it, because
# the supervisor deliberately starts the gateway with an empty environment.
_SERVICE = (
    f"#!{sys.executable}\n"
    + """
import json, os, signal, sys, time
from pathlib import Path
root = Path(sys.argv[0]).parent
name = Path(sys.argv[0]).name
if "-t" in sys.argv:
    sys.exit(int(os.environ.get("CONFIG_EXIT", "0")))
(root / (name + ".env")).write_text(json.dumps(dict(os.environ)))
def stop(*args):
    (root / (name + ".stopped")).touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
(root / (name + ".ready")).touch()
exit_code = root / (name + ".exit")
if exit_code.exists():
    peers = (root / "peers").read_text().split()
    deadline = time.monotonic() + 10
    while not all((root / (peer + ".ready")).exists() for peer in peers):
        if time.monotonic() > deadline:
            sys.exit(99)
        time.sleep(.01)
    sys.exit(int(exit_code.read_text()))
while True:
    time.sleep(.01)
"""
)


def _executable(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(0o755)
    return path


def _await(directory: Path, *names: str) -> None:
    deadline = time.monotonic() + 10
    while not all((directory / f"{name}.ready").exists() for name in names):
        if time.monotonic() > deadline:
            raise AssertionError(f"Supervisor did not start {names}")
        time.sleep(0.01)


def _stopped(directory: Path) -> set[str]:
    return {path.name.removesuffix(".stopped") for path in directory.glob("*.stopped")}


def _hold_before(env: dict[str, str], directory: Path, command: str) -> None:
    """Keep the supervisor from running `command`, so a signal lands first."""
    hold = directory / "hold"
    hold.write_text(
        f"""trap 'while [ "$BASH_COMMAND" = "{command.replace("$", chr(92) + "$")}" ]; do sleep .01; done' DEBUG
"""
    )
    env["BASH_ENV"] = str(hold)


def _terminate(script: Path, env: dict[str, str], directory: Path, *names: str) -> int:
    process = subprocess.Popen(["bash", str(script)], env=env, start_new_session=True)
    try:
        _await(directory, *names)
        process.terminate()
        return process.wait(timeout=10)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


@pytest.fixture
def app_supervisor(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    service = _executable(tmp_path / "service", _SERVICE)
    (tmp_path / "nginx").symlink_to(service)
    (tmp_path / "uvicorn").symlink_to(service)
    _executable(tmp_path / "envsubst", "#!/bin/sh\ncat\n")
    (tmp_path / "template").touch()
    (tmp_path / "peers").write_text("nginx uvicorn")
    source = (REPO_ROOT / "backend/unified/app.sh").read_text()
    source = source.replace("/app/.venv/bin/uvicorn", str(tmp_path / "uvicorn"))
    source = source.replace("/app/nginx-server.template", str(tmp_path / "template"))
    source = source.replace(
        "/tmp/printstash-nginx-server.conf", str(tmp_path / "rendered")
    )
    script = _executable(tmp_path / "app.sh", source)
    return script, {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}


class TestUnifiedApp:
    @pytest.mark.parametrize("service", ["nginx", "uvicorn"], ids=str)
    @pytest.mark.parametrize("code", [0, 7], ids=["restart", "failure"])
    def test_exits_when_a_child_stops(
        self, app_supervisor, tmp_path: Path, service: str, code: int
    ) -> None:
        script, env = app_supervisor
        (tmp_path / f"{service}.exit").write_text(str(code))

        result = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=15
        )

        assert result.returncode == code, result.stderr
        assert _stopped(tmp_path) == {"nginx", "uvicorn"} - {service}

    def test_shuts_down_on_sigterm(self, app_supervisor, tmp_path: Path) -> None:
        script, env = app_supervisor

        code = _terminate(script, env, tmp_path, "nginx", "uvicorn")

        assert code == 0
        assert _stopped(tmp_path) == {"nginx", "uvicorn"}

    @pytest.mark.parametrize("service", ["nginx", "uvicorn"], ids=str)
    def test_stops_a_service_told_to_stop_as_it_starts(
        self, app_supervisor, tmp_path: Path, service: str
    ) -> None:
        script, env = app_supervisor
        pid = {"nginx": "nginx_pid", "uvicorn": "api_pid"}[service]
        _hold_before(env, tmp_path, f"{pid}=$!")

        code = _terminate(script, env, tmp_path, service)

        assert code == 0
        assert service in _stopped(tmp_path)

    def test_rejects_invalid_nginx_configuration(
        self, app_supervisor, tmp_path: Path
    ) -> None:
        script, env = app_supervisor
        env["CONFIG_EXIT"] = "1"

        result = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=15
        )

        assert result.returncode == 1
        assert list(tmp_path.glob("*.ready")) == []


@pytest.fixture
def supervisor(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """run.sh with the gateway, the API entrypoint and root tools stubbed.

    The entrypoint stand-in records its arguments and runs the app service for
    `/app/unified-app.sh`; `setpriv` records how the gateway is started.
    """
    service = _executable(tmp_path / "service", _SERVICE)
    (tmp_path / "go2rtc").symlink_to(service)
    (tmp_path / "app").symlink_to(service)
    (tmp_path / "peers").write_text("go2rtc app")
    _executable(
        tmp_path / "entrypoint",
        f"""#!/bin/sh
printf '%s\\n' "$*" > {tmp_path / "entrypoint.args"}
[ "$1" = /app/unified-app.sh ] && exec {tmp_path / "app"}
exit 0
""",
    )
    _executable(
        tmp_path / "setpriv",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path({str(tmp_path / "setpriv.args")!r}).write_text(json.dumps(sys.argv[1:]))
args = sys.argv[1:]
while args[0].startswith("--"):
    args = args[2:] if args[0] == "--groups" else args[1:]
os.execv(args[0], args)
""",
    )
    _executable(
        tmp_path / "id",
        '#!/bin/sh\n[ "$1" = -u ] && echo "${FAKE_UID:-0}"\n',
    )
    # BSD stat differs from the image's GNU one; only `stat -c %g` is used.
    _executable(
        tmp_path / "stat",
        f"#!{sys.executable}\nimport os, sys\nprint(os.stat(sys.argv[-1]).st_gid)\n",
    )
    source = (REPO_ROOT / "backend/unified/run.sh").read_text()
    source = source.replace("/usr/local/bin/go2rtc", str(tmp_path / "go2rtc"))
    source = source.replace("/app/docker-entrypoint.sh", str(tmp_path / "entrypoint"))
    source = source.replace("setpriv --reuid", f"{tmp_path / 'setpriv'} --reuid")
    script = _executable(tmp_path / "run.sh", source)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PUID", "PGID", "TZ"}
    }
    return script, {
        **env,
        "PATH": f"{tmp_path}:{env['PATH']}",
        "PRINTSTASH_GPU_DEVICE_DIR": str(tmp_path / "no-gpu"),
        "VAULT_CAMERA_GATEWAY_URL": BUNDLED_GATEWAY_URL,
        "VAULT_JWT_SECRET": "api-only-secret",
    }


def _gateway_start(directory: Path) -> list[str]:
    return json.loads((directory / "setpriv.args").read_text())


class TestUnifiedRun:
    def test_starts_the_gateway_as_its_reserved_identity(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor

        _terminate(script, env, tmp_path, "go2rtc", "app")

        start = _gateway_start(tmp_path)
        assert start[:2] == [f"--reuid={CAMERA_ID}", f"--regid={CAMERA_ID}"]
        assert {"--clear-groups", "--no-new-privs", "--bounding-set=-all"} <= set(start)

    def test_hands_the_gateway_no_application_environment(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor

        _terminate(script, env, tmp_path, "go2rtc", "app")

        gateway_env = json.loads((tmp_path / "go2rtc.env").read_text())
        assert "VAULT_JWT_SECRET" not in gateway_env
        assert gateway_env["TZ"] == "UTC"

    def test_hands_the_gateway_the_render_node_group(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor
        gpu = tmp_path / "dri"
        gpu.mkdir()
        (gpu / "renderD128").touch()
        env.update(PRINTSTASH_GPU_DEVICE_DIR=str(gpu), PGID="23456")

        _terminate(script, env, tmp_path, "go2rtc", "app")

        start = _gateway_start(tmp_path)
        groups = start[start.index("--groups") + 1]
        assert groups == str((gpu / "renderD128").stat().st_gid)

    def test_never_hands_the_gateway_the_data_group(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor
        gpu = tmp_path / "dri"
        gpu.mkdir()
        (gpu / "renderD128").touch()
        env.update(
            PRINTSTASH_GPU_DEVICE_DIR=str(gpu),
            PGID=str((gpu / "renderD128").stat().st_gid),
        )

        _terminate(script, env, tmp_path, "go2rtc", "app")

        assert "--groups" not in _gateway_start(tmp_path)

    def test_starts_the_app_through_the_api_entrypoint(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor

        _terminate(script, env, tmp_path, "go2rtc", "app")

        assert (tmp_path / "entrypoint.args").read_text() == "/app/unified-app.sh\n"

    @pytest.mark.parametrize("service", ["go2rtc", "app"], ids=str)
    @pytest.mark.parametrize("code", [0, 7], ids=["restart", "failure"])
    def test_exits_when_a_child_stops(
        self, supervisor, tmp_path: Path, service: str, code: int
    ) -> None:
        script, env = supervisor
        (tmp_path / f"{service}.exit").write_text(str(code))

        result = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=15
        )

        assert result.returncode == code, result.stderr
        assert _stopped(tmp_path) == {"go2rtc", "app"} - {service}

    def test_shuts_down_on_sigterm(self, supervisor, tmp_path: Path) -> None:
        script, env = supervisor

        code = _terminate(script, env, tmp_path, "go2rtc", "app")

        assert code == 0
        assert _stopped(tmp_path) == {"go2rtc", "app"}

    @pytest.mark.parametrize("variable", ["PUID", "PGID"])
    def test_refuses_the_identity_reserved_for_the_gateway(
        self, supervisor, tmp_path: Path, variable: str
    ) -> None:
        script, env = supervisor
        env[variable] = CAMERA_ID

        result = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=15
        )

        assert result.returncode == 64
        assert "reserved for the bundled camera gateway" in result.stderr
        assert list(tmp_path.glob("*.ready")) == []

    def test_requires_root_to_isolate_the_gateway(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor
        env["FAKE_UID"] = "12345"

        result = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=15
        )

        assert result.returncode == 64
        assert "VAULT_CAMERA_GATEWAY_URL=" in result.stderr
        assert list(tmp_path.glob("*.ready")) == []

    @pytest.mark.parametrize(
        "gateway_url", ["", "http://camera-gateway:1984"], ids=["empty", "external"]
    )
    def test_leaves_the_bundled_gateway_stopped_for_another_url(
        self, supervisor, tmp_path: Path, gateway_url: str
    ) -> None:
        script, env = supervisor
        env.update(VAULT_CAMERA_GATEWAY_URL=gateway_url, FAKE_UID="12345")

        code = _terminate(script, env, tmp_path, "app")

        assert code == 0
        assert not (tmp_path / "go2rtc.ready").exists()

    @pytest.mark.parametrize("service", ["go2rtc", "app"], ids=str)
    def test_stops_a_service_told_to_stop_as_it_starts(
        self, supervisor, tmp_path: Path, service: str
    ) -> None:
        script, env = supervisor
        pid = {"go2rtc": "gateway_pid", "app": "app_pid"}[service]
        _hold_before(env, tmp_path, f"{pid}=$!")

        code = _terminate(script, env, tmp_path, service)

        assert code == 0
        assert service in _stopped(tmp_path)

    def test_runs_an_operator_command_through_the_api_entrypoint(
        self, supervisor, tmp_path: Path
    ) -> None:
        script, env = supervisor

        result = subprocess.run(
            ["bash", str(script), "python", "-m", "app.db.migrate"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        assert (
            tmp_path / "entrypoint.args"
        ).read_text() == "python -m app.db.migrate\n"
        assert list(tmp_path.glob("*.ready")) == []


class TestUnifiedGatewayDefinition:
    """The image, its supervisor and the gateway config name one gateway."""

    def test_points_the_api_at_the_gateway_the_supervisor_starts(self) -> None:
        dockerfile = (REPO_ROOT / "backend/unified/Dockerfile").read_text()
        supervisor = (REPO_ROOT / "backend/unified/run.sh").read_text()
        config = yaml.safe_load((REPO_ROOT / "backend/unified/go2rtc.yaml").read_text())

        assert f"VAULT_CAMERA_GATEWAY_URL={BUNDLED_GATEWAY_URL}" in dockerfile
        assert f"bundled_gateway_url={BUNDLED_GATEWAY_URL}\n" in supervisor
        assert f"http://{config['api']['listen']}" == BUNDLED_GATEWAY_URL

    def test_starts_the_gateway_as_the_identity_the_image_reserves(self) -> None:
        dockerfile = (REPO_ROOT / "backend/unified/Dockerfile").read_text()
        supervisor = (REPO_ROOT / "backend/unified/run.sh").read_text()

        assert f"--uid {CAMERA_ID} --gid {CAMERA_ID}" in dockerfile
        assert f"--gid {CAMERA_ID} printstash-camera" in dockerfile
        assert f"camera_id={CAMERA_ID}\n" in supervisor

    def test_keeps_every_gateway_listener_on_loopback(self) -> None:
        config = yaml.safe_load((REPO_ROOT / "backend/unified/go2rtc.yaml").read_text())

        assert config["api"]["listen"].startswith("127.0.0.1:")
        assert config["rtsp"]["listen"].startswith("127.0.0.1:")
        assert config["webrtc"]["listen"] == ""


@pytest.fixture
def compose_config():
    def render(**overrides: str) -> dict:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(REPO_ROOT / "docker-compose.yml"),
                "--env-file",
                "/dev/null",
                "config",
                "--format",
                "json",
            ],
            env={"PATH": os.environ["PATH"], **overrides},
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return json.loads(result.stdout)

    return render


class TestUnifiedCompose:
    def test_configures_standalone_deployment(self, compose_config) -> None:
        config = compose_config()
        service = config["services"]["printstash"]

        assert set(config["services"]) == {"printstash"}
        assert service["image"] == "ghcr.io/xiao-villamor/printstash:latest"
        assert [(port["published"], port["target"]) for port in service["ports"]] == [
            ("3000", 3000)
        ]
        assert [volume["target"] for volume in service["volumes"]] == ["/data"]
        assert service["restart"] == "unless-stopped"
        assert service["environment"]["VAULT_RESTART_ENABLED"] == "true"
        assert "VAULT_DB_URL" not in service["environment"]

    def test_accepts_deployment_overrides(self, compose_config) -> None:
        config = compose_config(
            PRINTSTASH_IMAGE="ghcr.io/example/printstash",
            PRINTSTASH_VERSION="1.2.3",
            PRINTSTASH_HTTP_PORT="8080",
        )
        service = config["services"]["printstash"]

        assert service["image"] == "ghcr.io/example/printstash:1.2.3"
        assert service["ports"][0]["published"] == "8080"
