"""Pinned local browser test package without executable or vendor content."""

import hashlib
import json

from app.core.config import _overlay
from app.modules.slicing import browser_runtime
from tests.factories.slicing import PROFILE

WASM = "engine-st.wasm"
HOST = "host.0f3228fe296b95e5.js"
CHUNK = "host-chunk.2eb1edc7a29e6cf5.js"
PRESET = "bbl-x1c-0.4.json"
OTHER = "muon3d-m1-0.4.json"


def browser_preset(name):
    settings = PROFILE.defaults.model_dump(mode="json")
    settings.update(
        outer_wall_speed=["120", "120"],
        enable_support="1",
        sparse_infill_density="27%",
        skirt_distance="3.5",
        initial_layer_print_height="0.22",
        name="Draft",
        machine_start_gcode="unpublished",
    )
    return {
        "machine": {
            "name": name + " nozzle",
            "printer_model": name,
            "nozzle_diameter": ["0.4"],
            "printable_area": ["0x0", "250x0", "250x160", "0x160"],
            "printable_height": "220",
            "extruder_offset": ["1x2"],
            "bed_exclude_area": ["0x0", "8x0", "8x5", "0x5"],
            "bed_exclude_volumes": "0..2;50x5,55x7,56x12",
        },
        "process": settings,
        "filaments": [
            {"name": "Spool", "filament_type": ["PLA"], "filament_diameter": ["1.75"]}
        ],
    }


def trust_bundle(monkeypatch, content):
    monkeypatch.setattr(
        browser_runtime,
        "PINNED_DIGESTS",
        {name: hashlib.sha256(data).hexdigest() for name, data in content.items()},
    )


def browser_bundle(tmp_path, monkeypatch):
    contents = {
        HOST: b"loader",
        CHUNK: b"chunk",
        "engine-st.mjs": b"glue",
        "manifest.json": b'{"version":"example"}',
        WASM: b"local wasm",
        PRESET: json.dumps(browser_preset("First")).encode(),
        OTHER: json.dumps(browser_preset("Second")).encode(),
    }
    folder = tmp_path / "engine"
    folder.mkdir()
    for name, data in contents.items():
        (folder / name).write_bytes(data)
    trust_bundle(monkeypatch, contents)
    monkeypatch.setitem(_overlay, "slicing_browser_runtime", str(folder))
    return folder, contents
