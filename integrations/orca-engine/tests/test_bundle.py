"""Offline materialization accepts only complete local preset chains with a reviewable digest."""

import json
import subprocess
from pathlib import Path

import pytest

from orca_engine.profiles import load_profile

RUNNER = Path(__file__).absolute().parents[1] / "printstash-orca"


def update(path, **values):
    path.write_text(json.dumps(json.loads(path.read_bytes()) | values))


@pytest.fixture
def tree(tmp_path, bundle):
    directory = tmp_path / "local"
    for path in bundle.glob("*.json"):
        target = directory / path.stem
        target.mkdir(parents=True)
        preset = json.loads(path.read_bytes())
        (target / f"{preset['name']}.json").write_bytes(path.read_bytes())
    process = directory / "process"
    update(process / "Standard.json", inherits="Base")
    (process / "Base.json").write_text(
        json.dumps({"name": "Base", "type": "process", "bridge_speed": "30"})
    )
    filament = directory / "filament"
    update(filament / "PLA.json", include=["Template"])
    (filament / "Template.json").write_text(
        json.dumps(
            {
                "name": "Template",
                "type": "filament",
                "instantiation": "false",
                "filament_density": ["1.24"],
                "filament_type": ["PETG"],
            }
        )
    )
    return directory


@pytest.fixture
def destination(tmp_path):
    return tmp_path / "approved"


def invoke(tree, destination, *, process="Standard"):
    return subprocess.run(
        [
            RUNNER,
            "bundle",
            tree,
            destination,
            "--machine",
            "Printer",
            "--process",
            process,
            "--filament",
            "PLA",
            "--surface",
            "Cool Plate",
            "--brim-type",
            "outer_only",
        ],
        capture_output=True,
        check=False,
        timeout=10,
    )


class TestBundle:
    def test_creates_reviewable_profile(self, tree, destination):
        source = tree / "process/Standard.json"
        original = source.read_bytes()

        result = invoke(tree, destination)

        assert result.returncode == 0, result.stdout
        profile = load_profile(destination)
        assert json.loads(result.stdout) == {"sha256": profile.sha256}
        assert profile.process["brim_type"] == "outer_only"
        assert profile.process["curr_bed_type"] == "Cool Plate"
        assert profile.process["bridge_speed"] == "30"
        assert len(profile.parents["process"]) == 1
        assert profile.filament["filament_density"] == ["1.24"]
        assert source.read_bytes() == original
        assert not (destination.parent / "config.json").exists()

    def test_preserves_higher_priority_settings(self, tree, destination):
        result = invoke(tree, destination)

        assert result.returncode == 0, result.stdout
        assert load_profile(destination).filament["filament_type"] == ["PLA"]

    @pytest.mark.parametrize(
        ("path", "change"),
        [
            ("process/Standard.json", {"inherits": "../other"}),
            ("process/Base.json", {"inherits": "Standard"}),
            ("process/Base.json", {"name": "other"}),
            ("process/Base.json", {"inherits": "Missing"}),
            ("filament/Template.json", {"post_process": ["script"]}),
            ("filament/Template.json", {"inherits": "Template"}),
            ("filament/Template.json", {"include": ["Template"]}),
            ("filament/Template.json", {"instantiation": "true"}),
            ("filament/PLA.json", {"include": ["Template", "Template"]}),
            ("filament/PLA.json", {"include": ["../../hidden"]}),
            ("filament/PLA.json", {"include": "wrong"}),
        ],
        ids=[
            "traversal",
            "cycle",
            "mismatch",
            "missing",
            "script",
            "template-ancestor",
            "nested",
            "not-template",
            "duplicate",
            "template-path",
            "malformed-include",
        ],
    )
    def test_refuses_unsafe_profile_source(self, tree, destination, path, change):
        update(tree / path, **change)

        result = invoke(tree, destination)

        assert result.returncode == 1, result.stdout
        assert json.loads(result.stdout)["code"] == "incompatible"
        assert not destination.exists()

    def test_refuses_preexisting_destination(self, tree, destination):
        destination.mkdir()
        original = destination / "machine.json"
        original.write_bytes(b"keep")

        result = invoke(tree, destination)

        assert result.returncode == 1
        assert original.read_bytes() == b"keep"

    def test_rejects_linked_template(self, tree, destination):
        template = tree / "filament/Template.json"
        hidden = tree / "hidden.json"
        template.rename(hidden)
        template.symlink_to(hidden)

        result = invoke(tree, destination)

        assert result.returncode == 1
        assert not destination.exists()

    @pytest.mark.parametrize("name", ["../other", "/absolute", "..", "x" * 161])
    def test_bounds_native_import(self, tree, destination, name):
        result = invoke(tree, destination, process=name)

        assert result.returncode == 1
        assert not destination.exists()
