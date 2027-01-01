"""Requests use the pinned local installation and cannot choose commands or paths."""

import fcntl
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from orca_engine.profiles import load_profile

RUNNER = Path(__file__).absolute().parents[1] / "printstash-orca"


def invoke(config, operation):
    result = subprocess.run(
        [RUNNER, "--config", config, operation],
        cwd=config.parent,
        capture_output=True,
        timeout=10,
        check=False,
    )
    return result.returncode, json.loads(result.stdout)


class TestFingerprint:
    def test_hashes_approved_snapshots(self, bundle):
        profile = load_profile(bundle)

        result = subprocess.run(
            [RUNNER, "fingerprint", bundle], check=True, capture_output=True
        )

        assert json.loads(result.stdout) == {"sha256": profile.sha256}


class TestCatalog:
    def test_refuses_unavailable_installation(self, config):
        code, error = invoke(config, "catalog")

        assert code != 0
        assert error["code"] == "unavailable"
        assert str(config.parent) not in error["error"]

    def test_rejects_changed_binary(self, config):
        (config.parent / "app/bin/orca-slicer").write_bytes(b"changed")

        code, error = invoke(config, "catalog")

        assert code != 0
        assert error["code"] == "unavailable"
        assert "binary" in error["error"].lower()

    def test_rejects_changed_profile(self, config, bundle):
        path = bundle / "machine.json"
        path.write_bytes(path.read_bytes() + b"\n")

        code, error = invoke(config, "catalog")

        assert code != 0
        assert error["code"] == "incompatible"

    def test_rejects_unexpected_config(self, config):
        config.write_text(
            json.dumps(json.loads(config.read_bytes()) | {"extra_cli_args": "--print"})
        )

        code, error = invoke(config, "catalog")

        assert code != 0
        assert error["code"] == "unavailable"


class TestValidate:
    def test_validates_without_slicing(self, config, request_file):
        before = set(config.parent.iterdir())

        result = invoke(config, "validate")

        assert result == (0, {"valid": True})
        assert set(config.parent.iterdir()) == before

    @pytest.mark.parametrize(
        ("offset", "value"),
        [
            (0, b"COLOR=\x10\x20\x30\xff"),
            (20, b"MATERIAL=PLA"),
            (132, b"\x01"),
            (-1, b"\x80"),
        ],
        ids=["color-header", "material-header", "attribute-low", "attribute-high"],
    )
    def test_surfaces_unsupported_color(self, config, request_file, offset, value):
        path = config.parent / "model.stl"
        with path.open("r+b") as stream:
            stream.seek(offset if offset >= 0 else path.stat().st_size + offset)
            stream.write(value)
        request = json.loads(request_file.read_bytes())
        request["source_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        request_file.write_text(json.dumps(request))

        status, problem = invoke(config, "validate")

        assert status != 0
        assert problem["code"] == "unsupported_color"

    @pytest.mark.parametrize(
        ("change", "problem"),
        [
            ({"settings": {"post_process": "script"}}, "incompatible"),
            ({"arguments": ["--print"]}, "invalid_plate"),
            ({"source_sha256": "a" * 64}, "invalid_source"),
            ({"binary_sha256": "x" * 64}, "incompatible"),
            ({"profile_sha256": "x" * 64}, "incompatible"),
            ({"profile_id": "missing"}, "incompatible"),
            ({"objects": []}, "invalid_plate"),
            ({"extra_sha256": None}, "invalid_plate"),
            ({"profile_id": []}, "incompatible"),
        ],
        ids=[
            "scripts",
            "flags",
            "source",
            "binary",
            "profile",
            "unlisted",
            "empty",
            "missing-extra",
            "malformed-id",
        ],
    )
    def test_rejects_bad_request(self, config, request_file, change, problem):
        request_file.write_text(
            json.dumps(json.loads(request_file.read_bytes()) | change)
        )

        code, error = invoke(config, "validate")

        assert code != 0
        assert error["code"] == problem
        assert 0 < len(error["error"]) <= 256
        assert str(config.parent) not in error["error"]


class TestSlice:
    def test_rejects_concurrent_slice(self, config, request_file):
        with (config.parent / "app/bin/orca-slicer").open("rb") as binary:
            fcntl.flock(binary, fcntl.LOCK_EX | fcntl.LOCK_NB)

            code, error = invoke(config, "slice")

        assert code != 0
        assert error["code"] == "unavailable"
        assert not (config.parent / "result.gcode").exists()

    def test_rejects_failed_run(self, config, request_file):
        code, error = invoke(config, "slice")

        assert code != 0
        assert error["code"] in ("failed", "unavailable")
        assert not (config.parent / "result.gcode").exists()
        assert not (config.parent / "settings.json").exists()
