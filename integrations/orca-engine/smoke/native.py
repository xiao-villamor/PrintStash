"""Opt-in operator contract for the installed engine. Never starts or contacts a printer."""

import hashlib
import json
import os
import resource
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from orca_engine.settings import read_settings

ROOT = Path(__file__).absolute().parents[1]
RUNNER = ROOT / "printstash-orca"
MODEL = ROOT.parents[1] / "testdata/benchy/3dbenchy.stl"
CONFIG = Path(os.environ["PRINTSTASH_ORCA_TEST_CONFIG"]).absolute()
IDENTIFIERS = tuple(json.loads(CONFIG.read_bytes())["profiles"])
POSE = {"source": 0, "x": 0, "y": 0, "rx": 0, "ry": 0, "rz": 0, "scale": 100}


def command(operation):
    return [RUNNER, "--config", CONFIG, operation]


@pytest.fixture(scope="module")
def catalog():
    return json.loads(subprocess.check_output(command("catalog"), timeout=15))


def stage(work, catalog, profile_id):
    profile = next(row for row in catalog["profiles"] if row["id"] == profile_id)
    shutil.copyfile(MODEL, work / "model.stl")
    request = {
        "profile_id": profile_id,
        "profile_sha256": profile["sha256"],
        "binary_sha256": catalog["binary_sha256"],
        "source_sha256": hashlib.sha256(MODEL.read_bytes()).hexdigest(),
        "extra_sha256": [],
        "objects": [POSE],
        "settings": profile["defaults"],
    }
    (work / "request.json").write_text(json.dumps(request))
    return request


def descendants(pid):
    try:
        children = (
            (Path("/proc") / str(pid) / "task" / str(pid) / "children")
            .read_text()
            .split()
        )
    except FileNotFoundError:
        return
    for child in children:
        yield int(child)
        yield from descendants(child)


def running_native_process(process):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        for pid in descendants(process.pid):
            try:
                if Path(os.readlink(f"/proc/{pid}/exe")).name == "orca-slicer":
                    return pid
            except FileNotFoundError:
                continue
        time.sleep(0.02)
    raise AssertionError("The installed Orca process never reached its isolated slice")


def stop(process, reason):
    if process.poll() is None:
        os.killpg(process.pid, reason)
    return process.communicate(timeout=10)


@pytest.fixture(scope="module")
def interrupted(tmp_path_factory, catalog):
    work = tmp_path_factory.mktemp("cancel")
    stage(work, catalog, IDENTIFIERS[0])
    with subprocess.Popen(
        command("slice"), cwd=work, start_new_session=True, stdout=subprocess.PIPE
    ) as process:
        try:
            child = running_native_process(process)
            root = Path("/proc") / str(child)
            snapshot = {
                "network": (root / "ns/net").stat().st_ino,
                "mount": (root / "ns/mnt").stat().st_ino,
                "pid": (root / "ns/pid").stat().st_ino,
                "cpu": resource.prlimit(child, resource.RLIMIT_CPU),
                "memory": resource.prlimit(child, resource.RLIMIT_AS),
                "file": resource.prlimit(child, resource.RLIMIT_FSIZE),
                "cpus": os.sched_getaffinity(child),
                "environment": (root / "environ").read_bytes(),
                "volumes": {
                    fields[4]: fields[5].split(",")
                    for fields in (
                        line.split()
                        for line in (root / "mountinfo").read_text().splitlines()
                    )
                },
                "paths": set(os.listdir(root / "root")),
            }
            pids = list(descendants(process.pid))
        finally:
            stop(process, signal.SIGKILL)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(
        Path(f"/proc/{child}").exists() for child in pids
    ):
        time.sleep(0.05)
    return snapshot, pids, work, process.returncode


class TestNative:
    def test_catalog(self, catalog):
        assert catalog["engine"] == "OrcaSlicer"
        assert catalog["version"] == "2.5.3"
        assert tuple(p["id"] for p in catalog["profiles"]) == IDENTIFIERS

    @pytest.mark.parametrize("profile_id", IDENTIFIERS)
    def test_isolated_native_slice(self, profile_id, catalog, tmp_path):
        request = stage(tmp_path, catalog, profile_id)

        result = subprocess.run(
            command("slice"),
            cwd=tmp_path,
            check=False,
            capture_output=True,
            timeout=130,
        )

        assert result.returncode == 0, result.stdout
        receipt = json.loads(result.stdout)
        assert (
            receipt["sha256"]
            == hashlib.sha256((tmp_path / "result.gcode").read_bytes()).hexdigest()
        )
        assert receipt["profile_sha256"] == request["profile_sha256"]
        assert receipt["binary_sha256"] == request["binary_sha256"]
        assert receipt["seconds"] > 0
        assert receipt["grams"] > 0
        assert receipt["layers"] > 0
        snapshot = json.loads((tmp_path / "settings.json").read_bytes())
        assert read_settings(snapshot["effective"]) == request["settings"]
        effective = snapshot["effective"]
        surface = {
            "Cool Plate": "cool_plate_temp",
            "Textured PEI Plate": "textured_plate_temp",
        }[effective["curr_bed_type"]]
        assert effective[surface] == snapshot["filament"][surface]
        assert (
            effective[surface + "_initial_layer"]
            == snapshot["filament"][surface + "_initial_layer"]
        )

    def test_protects_sandbox(self, interrupted):
        snapshot = interrupted[0]

        assert snapshot["network"] != Path("/proc/self/ns/net").stat().st_ino
        assert snapshot["mount"] != Path("/proc/self/ns/mnt").stat().st_ino
        assert snapshot["pid"] != Path("/proc/self/ns/pid").stat().st_ino
        assert max(snapshot["cpu"]) <= 90
        assert max(snapshot["memory"]) <= 2048 * 1024**2
        assert max(snapshot["file"]) <= 256 * 1024**2
        assert len(snapshot["cpus"]) <= 2
        assert b"HOME=/work\x00" in snapshot["environment"]
        assert b"PRINTSTASH_ORCA_TEST_CONFIG" not in snapshot["environment"]
        assert "ro" in snapshot["volumes"]["/"]
        assert "ro" in snapshot["volumes"]["/app"]
        assert "ro" in snapshot["volumes"]["/input"]
        assert not {"data", "home", "etc", "run", "root"} & snapshot["paths"]

    def test_cancel_native_slice(self, interrupted):
        _, pids, work, status = interrupted

        assert status == -signal.SIGKILL
        assert not [pid for pid in pids if Path(f"/proc/{pid}").exists()]
        assert not (work / "result.gcode").exists()
        assert not (work / "settings.json").exists()
