"""Partial or contradictory socket replies must never publish a plate in PrintStash."""

import hashlib
import json
import socket
import struct
import subprocess
import tempfile
from pathlib import Path

import pytest

from orca_engine import wire
from orca_engine.cli import Operation

CLIENT = Path(__file__).absolute().parents[1] / "printstash-orca-client"
GCODE = b"test data"
RECEIPT = json.dumps({"sha256": hashlib.sha256(GCODE).hexdigest()}).encode()


def frame(data):
    return struct.pack("!I", len(data)) + data


SUCCESS = b"PSO1\0" + frame(RECEIPT) + frame(b'{"process":{}}') + frame(GCODE)


@pytest.fixture
def respond(request_file):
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

        def call(data):
            with subprocess.Popen(
                [CLIENT, "--config", path, "slice"],
                cwd=request_file.parent,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as client:
                connection, _ = listener.accept()
                with connection, tempfile.TemporaryDirectory(dir=work) as host:
                    connection.settimeout(5)
                    assert (
                        wire.receive_request(connection, Path(host)) == Operation.SLICE
                    )
                    connection.sendall(data)
                    connection.shutdown(socket.SHUT_WR)
                reply, err = client.communicate(timeout=10)
                assert not err, err
                return client.returncode, json.loads(reply)

        yield call


class TestClient:
    def test_receives_complete_plate(self, respond, tmp_path):
        status, receipt = respond(SUCCESS)

        assert status == 0
        assert receipt == json.loads(RECEIPT)
        assert (tmp_path / "result.gcode").read_bytes() == GCODE
        assert json.loads((tmp_path / "settings.json").read_bytes()) == {"process": {}}

    def test_preserves_existing_result(self, respond, tmp_path):
        original = tmp_path / "result.gcode"
        original.write_bytes(b"keep")

        status, _ = respond(SUCCESS)

        assert status == 1
        assert original.read_bytes() == b"keep"
        assert not (tmp_path / "settings.json").exists()

    @pytest.mark.parametrize(
        "data",
        [
            SUCCESS[:-1],
            SUCCESS + b"more",
            SUCCESS.replace(GCODE, b"corrupted"),
            b"PSO1\0" + frame(RECEIPT) + struct.pack("!I", 4 * 1024**2 + 1),
            b"PSO1\0"
            + frame(RECEIPT)
            + frame(b"{}")
            + struct.pack("!I", 256 * 1024**2 + 1),
            b"PSO1\0" + frame(b"{}"),
            b"PSO1\0" + struct.pack("!I", 512 * 1024 + 1),
            b"PSO2\0",
            b"PSO1\xff",
        ],
        ids=[
            "truncated",
            "trailing",
            "hash",
            "snapshot-limit",
            "gcode-limit",
            "no-digest",
            "receipt-limit",
            "wrong-version",
            "status",
        ],
    )
    def test_rejects_corrupt_receipt(self, respond, tmp_path, data):
        status, problem = respond(data)

        assert status != 0
        assert problem["code"] == "unavailable"
        assert not (tmp_path / "result.gcode").exists()
        assert not (tmp_path / "settings.json").exists()

    @pytest.mark.parametrize(
        "config",
        [
            {"socket": "http://localhost:8000"},
            {"socket": "relative.sock"},
            {"socket": "/missing", "command": "other"},
            {"socket": "/missing"},
            {"socket": None},
        ],
        ids=["url", "relative", "unexpected-option", "missing", "invalid"],
    )
    def test_rejects_foreign_socket(self, tmp_path, config):
        path = tmp_path / "socket.json"
        path.write_text(json.dumps(config))

        result = subprocess.run(
            [CLIENT, "--config", path, "catalog"],
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
            check=False,
        )

        assert result.returncode == 1
        assert json.loads(result.stdout)["code"] == "unavailable"
        assert result.stderr == b""
