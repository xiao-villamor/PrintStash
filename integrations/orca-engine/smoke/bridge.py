"""Opt-in container and disconnect contracts for the Unix-only slicing service."""

import json
import os
import signal
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from native import (
    CONFIG,
    IDENTIFIERS,
    ROOT,
    command,
    descendants,
    running_native_process,
    stage,
    stop,
)

SERVICE = ROOT / "printstash-orca-service"
CLIENT = ROOT / "printstash-orca-client"
CONTAINER = "/opt/printstash-orca"
SOCKET_DIR = "/run/printstash-orca"


@pytest.fixture
def local_service(tmp_path):
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    with (
        tempfile.TemporaryDirectory() as work,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        directory = Path(work)
        directory.chmod(0o750)
        endpoint = directory / "engine.sock"
        listener.bind(str(endpoint))
        endpoint.chmod(0o660)
        listener.listen(1)
        listener.settimeout(20)
        yield listener, endpoint, spool


@pytest.fixture
def plate(tmp_path):
    path = tmp_path / "plate"
    path.mkdir()
    catalog = json.loads(subprocess.check_output(command("catalog"), timeout=15))
    stage(path, catalog, IDENTIFIERS[0])
    path.chmod(0o770)
    (path / "model.stl").chmod(0o640)
    (path / "request.json").chmod(0o640)
    return path


def service(spool, uid):
    return [SERVICE, "--config", CONFIG, "--uid", str(uid), "--spool", spool]


def remaining(tag):
    return subprocess.check_output(
        [
            "docker",
            "container",
            "ls",
            "--all",
            "--filter",
            f"name=^/{tag}$",
            "--format",
            "{{.ID}}",
        ],
        timeout=10,
    )


def run_container(plate, local_service):
    listener, endpoint, spool = local_service
    tag = "printstash-orca-contract-" + uuid.uuid4().hex
    cid = plate.parent / "container.id"
    runner = f"{CONTAINER}/printstash-orca-client --config {CONTAINER}/socket.json"
    operations = ("catalog", "validate", "slice")
    check = "".join(f"{runner} {operation}\n" for operation in operations)
    check += "sha256sum result.gcode\nwc -c settings.json"
    args = [
        "docker",
        "run",
        "--name",
        tag,
        "--cidfile",
        cid,
        "--pull",
        "never",
        "--restart=no",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit=64",
        "--memory=256m",
        "--cpus=1",
        "--user",
        f"10001:{os.getgid()}",
        "--mount",
        f"type=bind,src={ROOT},dst={CONTAINER},readonly",
        "--mount",
        f"type=bind,src={endpoint.parent},dst={SOCKET_DIR},readonly",
        "--mount",
        f"type=bind,src={plate},dst=/plate",
        "--workdir",
        "/plate",
        "--env",
        "PATH=/usr/bin:/bin",
        "--env",
        "TMPDIR=/plate",
        "--env",
        "HOME=/plate",
        "--entrypoint",
        "/bin/sh",
        os.environ["PRINTSTASH_ORCA_TEST_IMAGE"],
        "-ec",
        check,
    ]
    with (
        tempfile.TemporaryFile(dir=plate.parent) as output,
        subprocess.Popen(args, stdout=output, stderr=subprocess.PIPE) as client,
    ):
        try:
            for operation in operations:
                connection, _ = listener.accept()
                with connection:
                    host = subprocess.run(
                        service(spool, 10001),
                        stdin=connection,
                        capture_output=True,
                        timeout=140,
                        check=False,
                    )
                assert host.returncode == 0, (operation, host.stderr)
            _, err = client.communicate(timeout=20)
            output.seek(0)
            out = output.read()
            assert client.returncode == 0, (out, err)
        finally:
            if client.poll() is None:
                client.kill()
                client.wait()
            if cid.exists() and remaining(tag):
                subprocess.run(
                    ["docker", "rm", "--force", cid.read_text().strip()],
                    timeout=20,
                    check=True,
                )
    assert not remaining(tag)
    return out.splitlines()


class TestBridge:
    def test_real_bridge(self, plate, local_service):
        catalog, validation, receipt, digest, size = run_container(plate, local_service)

        assert (
            json.loads(catalog)["binary_sha256"] == json.loads(receipt)["binary_sha256"]
        )
        assert json.loads(validation) == {"valid": True}

        assert json.loads(receipt)["sha256"] == digest.split()[0].decode()
        assert json.loads(receipt)["engine"] == "OrcaSlicer"
        assert json.loads(receipt)["layers"] > 0
        assert int(size.split()[0]) > 0
        assert list(local_service[2].iterdir()) == []

    def test_cancel_bridge(self, plate, local_service):
        listener, endpoint, spool = local_service
        config = plate / "socket.json"
        config.write_text(json.dumps({"socket": str(endpoint)}))
        with subprocess.Popen(
            [CLIENT, "--config", config, "slice"],
            cwd=plate,
            start_new_session=True,
            stdout=subprocess.PIPE,
        ) as client:
            try:
                connection, _ = listener.accept()
                with (
                    connection,
                    subprocess.Popen(
                        service(spool, os.getuid()), stdin=connection
                    ) as host,
                ):
                    try:
                        running_native_process(host)
                        pids = list(descendants(host.pid))
                    finally:
                        stop(client, signal.SIGKILL)
                    status = host.wait(timeout=10)
            finally:
                stop(client, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(
            Path(f"/proc/{pid}").exists() for pid in pids
        ):
            time.sleep(0.05)

        assert status != 0
        assert not [pid for pid in pids if Path(f"/proc/{pid}").exists()]
        assert list(spool.iterdir()) == []
        assert not (plate / "result.gcode").exists()
