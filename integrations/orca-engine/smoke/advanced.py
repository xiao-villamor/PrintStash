"""Opt-in real engine proofs using locally generated meshes and no printer I/O."""

import hashlib
import io
import json
import os
import re
import struct
import subprocess
from pathlib import Path

import pytest
from orca_engine import gcode, sandbox
from orca_engine.files import MIB, regular
from orca_engine.inputs import prepare_inputs
from orca_engine.output import _metrics
from orca_engine.palette import Slot
from orca_engine.profiles import load_profile
from orca_engine.startup import Startup

ROOT = Path(__file__).absolute().parents[1]
CONFIG = Path(os.environ["PRINTSTASH_ORCA_TEST_CONFIG"]).absolute()
COMMAND = [ROOT / "printstash-orca", "--config", CONFIG]
POSE = {"source": 0, "x": 0, "y": 0, "rx": 0, "ry": 0, "rz": 0, "scale": 100}
BOX = {"kind": "modifier", "x": 0, "y": 0, "z": 2, "width": 10, "depth": 8, "height": 4}
COLORS = ("#AF0031", "#00A0EE", "#031011", "#FFEF88")


def prism(overhang=False):
    edges = [(0, 0), (24, 0), (24, 4), (0, 4)]
    cap = [(0, 1, 2), (0, 2, 3)]
    if overhang:
        edges = [(0, 0), (6, 0), (6, 8), (20, 8), (20, 12), (0, 12)]
        cap = [(0, 1, 2), (0, 2, 5), (2, 3, 4), (2, 4, 5)]
    points = [(x, y, z) for y in (0, 18) for x, z in edges]
    n = len(edges)
    triangles = cap + [(k + n, j + n, i + n) for i, j, k in cap]
    for i in range(n):
        j = (i + 1) % n
        triangles.extend([(i, i + n, j + n), (i, j + n, j)])
    return _stl(points, triangles)


def _stl(points, triangles):
    return struct.pack("<80sI", b"PrintStash Synthetic", len(triangles)) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *points[i], *points[j], *points[k], 0)
        for i, j, k in triangles
    )


@pytest.fixture(scope="module")
def machine():
    catalog = json.loads(subprocess.check_output([*COMMAND, "catalog"], timeout=15))
    row = next((p for p in catalog["profiles"] if p.get("multicolor")), None)
    if row is None:
        pytest.fail("The advanced smoke tests require an approved multicolor profile")
    return {
        "binary_sha256": catalog["binary_sha256"],
        "profile_id": row["id"],
        "profile_sha256": row["sha256"],
    }


@pytest.fixture(scope="module")
def render(machine, tmp_path_factory):
    def run(*edits, overhang=False, count=0, expert=None, mesh=None, process=None):
        work = tmp_path_factory.mktemp("plate")
        model = prism(overhang) if mesh is None else mesh
        (work / "model.stl").write_bytes(model)
        slots = [
            {
                "profile_id": machine["profile_id"],
                "profile_sha256": machine["profile_sha256"],
                "color": color,
            }
            for color in COLORS[:count]
        ]
        settings = {"brim_type": "no_brim", "skirt_loops": 0}
        if process:
            settings.update(process)
        if expert:
            settings["expert"] = expert
        if overhang:
            settings.update(
                enable_support=True,
                support_type="normal(auto)",
                support_threshold_angle=20,
            )
        request = machine | {
            "source_sha256": hashlib.sha256(model).hexdigest(),
            "objects": [POSE | edit for edit in edits],
            "settings": settings,
            "filaments": slots,
        }
        (work / "request.json").write_text(json.dumps(request))
        result = subprocess.run(
            [*COMMAND, "slice"], cwd=work, capture_output=True, check=False, timeout=125
        )
        assert result.returncode == 0, result.stdout
        data = (work / "result.gcode").read_bytes()
        receipt = json.loads(result.stdout)
        assert hashlib.sha256(data).hexdigest() == receipt["sha256"]
        return receipt, data, json.loads((work / "settings.json").read_bytes())

    return run


@pytest.fixture(scope="module")
def standard(render):
    return render({})[0]


@pytest.fixture(scope="module")
def cantilever(render):
    return render({}, overhang=True)[0]


class TestAdvancedNative:
    @pytest.mark.parametrize("count", [0, 2], ids=["single", "two-slots"])
    def test_reports_terminal_travel_at_a_sharp_tip(self, render, count):
        tip = _stl(
            [(0, 0, 0), (10, 0, 0), (1, 20, 0), (2, 3, 30)],
            [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)],
        )
        pieces = (
            [{"x": -15, "filament": 1}, {"x": 15, "filament": 2}] if count else [{}]
        )

        result, data, _ = render(
            *pieces,
            count=count,
            mesh=tip,
            process={"layer_height": 0.2, "wall_loops": 4, "wall_generator": "classic"},
        )

        assert result["warnings"] == ["travel_only_last_layer"]
        assert data.count(b"; CHANGE_LAYER\n") == result["layers"]
        if count:
            assert len(result["filament_grams"]) == count
            assert sum(result["filament_grams"]) == pytest.approx(
                result["grams"], abs=0.00025
            )
            assert b"M620 S1A" in data.rsplit(b"; CHANGE_LAYER\n", 1)[1]

    def test_applies_object_settings(self, render, standard):
        walls, _, _ = render({"overrides": {"wall_loops": 5}})
        slow, _, _ = render(
            {"overrides": {"outer_wall_speed": 35, "inner_wall_speed": 55}}
        )

        assert walls["grams"] > standard["grams"]
        assert slow["seconds"] > standard["seconds"]
        assert slow["grams"] == standard["grams"]

    def test_places_local_modifiers(self, render, standard):
        filled, _, _ = render(
            {"modifiers": [BOX | {"overrides": {"sparse_infill_density": 75}}]}
        )
        cut, _, _ = render({"modifiers": [BOX | {"kind": "negative"}]})

        assert cut["grams"] < standard["grams"] < filled["grams"]

    @pytest.mark.parametrize(
        "block",
        [
            {"supports": [{"first": 12, "last": 13, "mode": "block"}]},
            {
                "modifiers": [
                    BOX
                    | {
                        "kind": "support_blocker",
                        "width": 14,
                        "x": 3,
                        "depth": 18,
                        "z": 8,
                    }
                ]
            },
        ],
        ids=["faces", "box"],
    )
    def test_blocks_only_the_overhang(self, render, cantilever, block):
        receipt, data, _ = render(block, overhang=True)

        assert 0 < receipt["grams"] < cantilever["grams"]
        assert b"; FEATURE: Support" not in data
        assert b"; FEATURE: Outer wall" in data

    @pytest.mark.parametrize(
        "edits,count",
        [
            ([{"x": -24}, {"x": 24, "filament": 2}], 2),
            (
                [
                    {
                        "colors": [
                            {"first": 0, "last": 1, "filament": 2},
                            {"first": 2, "last": 3, "filament": 3},
                            {"first": 4, "last": 5, "filament": 4},
                        ]
                    }
                ],
                4,
            ),
        ],
        ids=["objects", "faces"],
    )
    def test_records_each_real_material(self, render, edits, count):
        receipt, data, snapshot = render(*edits, count=count)

        assert set(re.findall(rb"^\s*T([0-3])\s*$", data, re.MULTILINE)) == {
            str(i).encode() for i in range(count)
        }
        assert [s["color"] for s in snapshot["filaments"]] == list(COLORS[:count])
        assert snapshot["effective"]["filament_colour"] == list(COLORS[:count])
        assert len(receipt["filament_grams"]) == count
        assert all(mass > 0 for mass in receipt["filament_grams"])
        assert sum(receipt["filament_grams"]) == pytest.approx(
            receipt["grams"], abs=0.00025
        )
        cost = sum(
            float(price) * grams / 1000
            for price, grams in zip(
                snapshot["effective"]["filament_cost"],
                receipt["filament_grams"],
                strict=True,
            )
        )
        assert receipt["filament_cost"] == pytest.approx(cost, abs=0.0051)

    @pytest.mark.parametrize("support,interface", [(1, 2), (2, 1), (2, 2), (0, 2)])
    def test_assigns_support_to_the_selected_extruder(self, render, support, interface):
        edits = {"support_filament": support, "support_interface_filament": interface}
        receipt, data, snapshot = render({}, overhang=True, count=2, expert=edits)
        roles = {b"Support": set(), b"Support interface": set(), b"Outer wall": set()}
        active, role = None, b""
        for line in data.splitlines():
            if line.startswith(b"; FEATURE: "):
                role = line.removeprefix(b"; FEATURE: ")
            elif change := re.fullmatch(rb"T([01])", line.strip()):
                active = int(change[1]) + 1
            elif role in roles and re.match(rb"^G[123] [XY].* E[.0-9]", line):
                roles[role].add(active)

        assert roles == {
            b"Support": {support or 1},
            b"Support interface": {interface},
            b"Outer wall": {1},
        }
        assert all(g > 0 for g in receipt["filament_grams"])
        assert sum(receipt["filament_grams"]) == pytest.approx(
            receipt["grams"], abs=0.00025
        )
        for key, value in edits.items():
            assert snapshot["effective"][key] == snapshot["process"][key] == str(value)

    def test_applies_real_expert_settings(self, render):
        expert = {
            "initial_layer_print_height": 0.24,
            "initial_layer_infill_speed": 65,
            "initial_layer_acceleration": 700,
            "top_shell_thickness": 1.2,
            "bottom_shell_thickness": 0.8,
            "top_surface_pattern": "concentric",
            "bottom_surface_pattern": "rectilinear",
            "top_surface_speed": 130,
            "default_acceleration": 11000,
            "outer_wall_acceleration": 3500,
            "inner_wall_acceleration": 6500,
            "support_on_build_plate_only": True,
            "support_top_z_distance": 0.25,
            "support_bottom_z_distance": 0.15,
            "support_object_xy_distance": 0.4,
            "support_interface_top_layers": 3,
            "support_interface_bottom_layers": 1,
            "support_speed": 125,
            "support_interface_speed": 75,
            "ironing_type": "top",
            "ironing_flow": 12,
            "ironing_spacing": 0.18,
            "ironing_speed": 45,
            "close_fan_the_first_x_layers": 2,
            "fan_min_speed": 60,
            "fan_max_speed": 85,
            "overhang_fan_speed": 75,
        }

        receipt, data, snapshot = render(
            {"x": -24}, {"x": 24, "filament": 2}, count=2, expert=expert
        )

        effective = snapshot["effective"]
        assert b"; FEATURE: Ironing" in data
        assert b"M204 S700" in data
        assert b"M204 S11000" in data
        assert effective["initial_layer_print_height"] == "0.24"
        assert effective["fan_min_speed"] == ["60"] * 4
        assert effective["fan_max_speed"] == ["85"] * 4
        assert effective["support_object_xy_distance"] == "0.4"
        assert effective["ironing_flow"] == "12%"
        assert receipt["filament_cost"] > 0

    def test_preserves_unused_slots(self, render):
        receipt, data, _ = render({"filament": 2}, count=4)

        assert receipt["filament_grams"] == [0, receipt["grams"], 0, 0]
        assert b"M620 S1A" in data


def _toolpaths(machine, work, *, support):

    config = json.loads(CONFIG.read_bytes())
    identifier = machine["profile_id"]
    chosen = load_profile(Path(config["profiles"][identifier]["directory"]))
    assert chosen.sha256 == machine["profile_sha256"]
    settings = {"brim_type": "no_brim", "skirt_loops": 0}
    if support:
        settings.update(
            enable_support=True,
            support_type="normal(auto)",
            support_threshold_angle=20,
            expert={"support_filament": 2, "support_interface_filament": 1},
        )
    profile = chosen.apply(settings, slots=2)
    slots = tuple(Slot(identifier, profile, color) for color in COLORS[:2])
    data = prism(support)
    (work / "model.stl").write_bytes(data)
    objects = (
        [POSE] if support else [POSE | {"x": -24}, POSE | {"x": 24, "filament": 2}]
    )
    dest = work / "inputs"
    project = prepare_inputs(
        work, [hashlib.sha256(data).hexdigest()], objects, profile, dest, slots
    )
    libraries = Path(config["libraries"]) if "libraries" in config else None
    with (
        sandbox.installed(
            Path(config["app"]), libraries, config["binary_sha256"], True
        ) as engine,
        sandbox.run(
            engine, dest, len(objects), project=project is not None, slots=len(slots)
        ) as fd,
    ):
        with regular("plate_1.gcode", 8 * MIB, directory=fd, output=True) as stream:
            data = stream.read()
        with regular(
            "plate_1.statistics.json", 8 * MIB, directory=fd, output=True
        ) as stream:
            stats = json.load(stream)
    summary = _metrics(stats, len(objects), profile, palette=slots)

    def verify(candidate):
        return gcode.digest(
            io.BytesIO(candidate),
            summary,
            "marlin",
            profile.bed,
            startup=Startup(profile),
            palette=slots,
        )

    assert verify(data) == hashlib.sha256(data).hexdigest()
    return data, verify


@pytest.fixture(scope="module")
def toolpaths(machine, tmp_path_factory):
    return _toolpaths(machine, tmp_path_factory.mktemp("verification"), support=False)


@pytest.fixture(scope="module")
def support_toolpaths(machine, tmp_path_factory):
    return _toolpaths(machine, tmp_path_factory.mktemp("supports"), support=True)


class TestToolChangeIntegrity:
    def test_rejects_misdirected_support(self, support_toolpaths):
        data, verify = support_toolpaths
        modified = data.replace(
            b"; FEATURE: Support interface\n", b"; FEATURE: Support\n", 1
        )
        assert modified != data
        with pytest.raises(ValueError):
            verify(modified)

    @pytest.mark.parametrize("case", ["marker", "first", "return"])
    def test_rejects_mismatched_independent_lift(self, support_toolpaths, case):
        data, verify = support_toolpaths
        marker = re.search(rb"^; Z_HEIGHT: ([0-9]+\.[0-9]{4,6})$", data, re.MULTILINE)
        assert marker
        if case == "marker":
            changed = marker
        else:
            feed = b"1200" if case == "first" else b"3000"
            changed = re.compile(
                rb"^G1 Z([0-9]+\.[0-9]{4,5}) F" + feed + rb"$", re.MULTILINE
            ).search(data, marker.end())
            assert changed
        modified = (
            data[: changed.start(1)]
            + str(float(changed[1]) + 0.0002).encode()
            + data[changed.end(1) :]
        )
        with pytest.raises(ValueError):
            verify(modified)

    def test_produces_paths_inside_assigned_objects(self, toolpaths):
        data, _ = toolpaths
        points = [[], []]
        tool = active = None
        for line in data.splitlines():
            if match := re.fullmatch(rb"T([01])", line.strip()):
                tool = int(match[1])
            elif match := re.match(rb"; printing object object-([01])\.stl ", line):
                active = int(match[1])
            elif line.startswith(b"; stop printing object object-"):
                active = None
            elif active is not None and (
                move := re.match(rb"G1 X([.0-9]+) Y([.0-9]+) E([.0-9]+)", line)
            ):
                assert tool == active
                points[active].append((float(move[1]), float(move[2]) + 2))

        for center, paths in zip((104, 152), points, strict=True):
            assert len(paths) > 50
            xs, ys = zip(*paths, strict=True)
            assert center - 12 <= min(xs) < center - 11
            assert center + 11 < max(xs) <= center + 12
            assert 119 <= min(ys) < 120
            assert 136 < max(ys) <= 137

    @pytest.mark.parametrize(
        "pattern,change",
        [
            (rb"^M620 S1A$", b"M620 S3A"),
            (rb"^T1$", b"T0"),
            (rb"^T1$", b"T"),
            (rb"^M204 S9000$", b"M204 S500"),
            (rb"^G1 Z[.0-9]+ F1200$", b"G1 Z* F1200"),
            (rb"^M620\.11 S1 I0 ", b"M620.11 S1 I* "),
            (rb"^G1 Y265 F3000$", b"G1 Y999 F3000"),
            (rb"^G1 E23\.7.*$", b"G1 E99"),
            (rb"^G1 Z[.0-9]+ F1200$", b"G1 Z130 F1200"),
            (rb"^M621 S1A$", b"G1 X999 Y999 E1\nM621 S1A"),
            (rb"^M621 S1A$", b"M621 S1A\nG1 X999 Y999 E1"),
            (rb"^M621 S1A$", b"M621 S0A"),
            (rb"^M621 S1A$", b"M621 S1A\nT0"),
        ],
        ids=[
            "undeclared",
            "switch",
            "missing-slot",
            "acceleration",
            "placeholder-z",
            "placeholder-slot",
            "park",
            "purge",
            "hop",
            "inside",
            "resume",
            "marker",
            "injected",
        ],
    )
    def test_rejects_corrupted_tool_change(self, toolpaths, pattern, change):
        data, verify = toolpaths
        start = data.index(b"M620 S1A\n", data.index(b"; CHANGE_LAYER"))
        tampered = data[:start] + re.sub(
            pattern, change, data[start:], count=1, flags=re.MULTILINE
        )
        assert tampered != data

        with pytest.raises(ValueError):
            verify(tampered)
