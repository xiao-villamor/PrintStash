"""Small complete single-material native bundles exercise real file boundaries."""

import hashlib
import json
from pathlib import Path

import pytest
from presets import PROCESS, mesh

from orca_engine.profiles import load_profile


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    directory = tmp_path / "profiles"
    directory.mkdir()
    machine = {
        "type": "machine",
        "name": "Printer",
        "printer_model": "Desk",
        "printer_variant": "0.4",
        "nozzle_diameter": ["0.4"],
        "extruder_offset": ["0x0"],
        "printable_area": ["0x0", "120x0", "120x130", "0x130"],
        "printable_height": "140",
        "bed_exclude_area": [],
        "min_layer_height": ["0.08"],
        "max_layer_height": ["0.28"],
        "gcode_flavor": "marlin",
    }
    filament = {
        "type": "filament",
        "name": "PLA",
        "filament_type": ["PLA"],
        "compatible_printers": ["Printer"],
        "filament_diameter": ["1.75"],
        "nozzle_temperature": ["210"],
        "nozzle_temperature_initial_layer": ["210"],
        "nozzle_temperature_range_low": ["190"],
        "nozzle_temperature_range_high": ["240"],
        "cool_plate_temp": ["35"],
        "cool_plate_temp_initial_layer": ["35"],
    }
    process = PROCESS | {
        "type": "process",
        "name": "Standard",
        "post_process": [],
        "compatible_printers": ["Printer"],
        "initial_layer_print_height": "0.2",
        "print_sequence": "by layer",
        "skirt_distance": "2",
    }
    for preset in [machine, filament, process]:
        (directory / f"{preset['type']}.json").write_text(json.dumps(preset))
    return directory


@pytest.fixture
def config(bundle, tmp_path):
    app = tmp_path / "app"
    (app / "bin").mkdir(parents=True)
    file = app / "bin/orca-slicer"
    file.write_bytes(b"not an executable")
    file.chmod(0o755)
    profile = load_profile(bundle)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "app": str(app),
                "binary_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                "profiles": {
                    "basic": {"directory": str(bundle), "sha256": profile.sha256}
                },
            }
        )
    )
    return path


@pytest.fixture
def request_file(config):
    metadata = json.loads(config.read_bytes())
    profile = metadata["profiles"]["basic"]
    input_file = config.parent / "model.stl"
    input_file.write_bytes(mesh())
    request_path = config.parent / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "binary_sha256": metadata["binary_sha256"],
                "source_sha256": hashlib.sha256(input_file.read_bytes()).hexdigest(),
                "profile_id": "basic",
                "profile_sha256": profile["sha256"],
                "settings": {"wall_loops": 2},
                "objects": [
                    {
                        "source": 0,
                        "x": 0,
                        "y": 0,
                        "rx": 0,
                        "ry": 0,
                        "rz": 0,
                        "scale": 100,
                    }
                ],
                "extra_sha256": [],
            }
        )
    )
    return request_path
