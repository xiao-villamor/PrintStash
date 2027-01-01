"""Only the expected local peer can submit bounded plate data to the fixed host runner."""

import json
import os
import socket
import struct
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).absolute().parents[1]
SERVICE = ROOT / "printstash-orca-service"
CLIENT = ROOT / "printstash-orca-client"


def host(config, connection, uid):
    return subprocess.run(
        [
            SERVICE,
            "--config",
            config,
            "--uid",
            str(uid),
            "--spool",
            config.parent / "spool",
        ],
        stdin=connection,
        capture_output=True,
        timeout=25,
        check=False,
    )


@pytest.fixture
def spool(tmp_path):
    directory = tmp_path / "spool"
    directory.mkdir(mode=0o700)
    return directory


@pytest.fixture
def bridge(config, spool):
    with (
        tempfile.TemporaryDirectory() as work,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        endpoint = Path(work) / "engine.sock"
        listener.bind(str(endpoint))
        listener.listen(1)
        listener.settimeout(10)
        path = Path(work) / "client.json"
        path.write_text(json.dumps({"socket": str(endpoint)}))

        def call(operation):
            with subprocess.Popen(
                [CLIENT, "--config", path, operation],
                cwd=config.parent,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as client:
                connection, _ = listener.accept()
                with connection:
                    service = host(config, connection, os.getuid())
                data, err = client.communicate(timeout=15)
                assert service.returncode == 0, service.stderr
                assert not err, err
                return client.returncode, json.loads(data)

        yield call


class TestService:
    def test_validation_roundtrip(self, bridge, request_file, spool):
        identity = request_file.read_bytes()

        result = bridge("validate")

        assert result == (0, {"valid": True})
        assert list(spool.iterdir()) == []
        assert request_file.read_bytes() == identity

    def test_validates_large_plate_over_socket(self, bridge, request_file, spool):
        request = json.loads(request_file.read_bytes())
        request["settings"]["expert"] = {"initial_layer_print_height": 0.24}
        request["objects"][0]["overrides"] = {"wall_loops": 4}
        data = json.dumps(request).encode().ljust(1024**2)
        request_file.write_bytes(data)

        result = bridge("validate")

        assert result == (0, {"valid": True})
        assert list(spool.iterdir()) == []
        assert request_file.read_bytes() == data

    def test_multipart_plate(self, bridge, request_file):
        request = json.loads(request_file.read_bytes())
        pose = request["objects"][0]
        request["objects"] = [pose | {"x": -20}, pose | {"source": 1, "x": 20}]
        request["extra_sha256"] = [request["source_sha256"]]
        request_file.write_text(json.dumps(request))
        source = (request_file.parent / "model.stl").read_bytes()
        (request_file.parent / "extra-1.stl").write_bytes(source)

        result = bridge("validate")

        assert result == (0, {"valid": True})

    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ({"filename": "/etc/passwd"}, "invalid_plate"),
            ({"command": "print"}, "invalid_plate"),
            ({"source_sha256": "a" * 64}, "invalid_source"),
            ({"settings": {"post_process": "script"}}, "incompatible"),
            ({"profile_id": "other"}, "incompatible"),
        ],
        ids=["path", "command", "source", "script", "profile"],
    )
    def test_preserves_refusal(self, bridge, request_file, spool, change, code):
        request_file.write_text(
            json.dumps(json.loads(request_file.read_bytes()) | change)
        )

        status, problem = bridge("slice")

        assert status != 0
        assert problem["code"] == code
        assert list(spool.iterdir()) == []
        assert not (request_file.parent / "result.gcode").exists()
        assert str(request_file.parent) not in problem["error"]

    def test_refuses_untrusted_peer(self, config, spool):
        client, connection = socket.socketpair()
        with client, connection:
            client.sendall(b"PSO1C")

            result = host(config, connection, os.getuid() + 1)

        assert result.returncode != 0
        assert list(spool.iterdir()) == []

    @pytest.mark.parametrize(
        "data",
        [
            b"FOO1C",
            b"PSO1B",
            b"PSO1F",
            b"PSO1S" + struct.pack("!I", 1024**2 + 1),
            b"PSO1V"
            + struct.pack("!I", 2)
            + b"{}"
            + struct.pack("!I", 50 * 1024**2 + 1),
            b"PSO1Cextra",
            b"PSO1S" + struct.pack("!I", 4) + b"bad!",
        ],
        ids=[
            "version",
            "bundle",
            "fingerprint",
            "request",
            "source",
            "trailing",
            "bad-json",
        ],
    )
    def test_rejects_malformed_protocol(self, config, spool, data):
        client, connection = socket.socketpair()
        with client, connection:
            client.sendall(data)

            result = host(config, connection, os.getuid())

        assert result.returncode != 0
        assert list(spool.iterdir()) == []
        assert result.stderr == b""

    def test_interrupted_request(self, config, spool):
        client, connection = socket.socketpair()
        client.sendall(b"PSO1S" + struct.pack("!I", 500))
        client.close()

        with connection:
            result = host(config, connection, os.getuid())

        assert result.returncode != 0
        assert list(spool.iterdir()) == []
        assert result.stderr == b""
