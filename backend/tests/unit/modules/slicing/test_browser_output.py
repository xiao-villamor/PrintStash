"""A client-supplied toolpath is hostile even when its digest is correct.

These miniature programs use test-only fingerprints and synthetic presets. They
exercise the same public inspection boundary without shipping vendor files.
"""

import json
import os

import pytest

from app.core.cancellation import OperationCancelled
from app.core.errors import ErrorKind, OperationError
from app.modules.slicing import browser_output, browser_runtime
from app.schemas.slicing import SlicePlan
from tests.factories.slicing import PROFILE, slice_plan
from tests.factories.slicing_browser import OTHER, browser_bundle, trust_bundle
from tests.factories.slicing_program import (
    CONTROLS,
    DEPOSIT,
    M1,
    MARKER,
    PROBE,
    X1,
    browser_program,
    program_digest,
)


def _plan(machine):
    item = slice_plan(1, 2, 3, "a" * 64).model_dump(mode="json")
    preset = browser_runtime.PINNED_DIGESTS[machine + ".json"]
    item["engine"] = {
        "id": "browser",
        "name": "Muon3D",
        "version": "0.6.0-m1.9",
        "execution": "browser",
        "binary_sha256": browser_runtime.PINNED_DIGESTS["engine-st.wasm"],
        "provider_sha256": "f" * 64,
    }
    item["profile"].update(id=machine, sha256=preset)
    item["profile"]["bed"] = {
        "width": 200 if machine == M1 else 256,
        "depth": 180 if machine == M1 else 256,
        "height": 165 if machine == M1 else 250,
        "origin_y": 0 if machine == M1 else -2,
        "exclusions": [{"left": -48, "right": -46, "front": -27, "back": -25}],
    }
    item["configuration"].update(
        engine_id="browser",
        profile_id=machine,
        profile_sha256=preset,
        settings={
            **PROFILE.defaults.model_dump(mode="json"),
            "support_type": "tree(auto)",
        },
    )
    item["warnings"] = ["browser_output_unverified"]
    return SlicePlan.model_validate(item)


@pytest.fixture
def program(monkeypatch):
    return browser_program(monkeypatch)


def _inspect(
    tmp_path, text, plan=None, cancelled=lambda: False, *, model_height_mm=None
):
    path = tmp_path / "draft.gcode"
    path.write_bytes(text.encode())
    return browser_output.inspect(
        path,
        plan or _plan(X1),
        program_digest(text),
        cancelled=cancelled,
        model_height_mm=model_height_mm,
    )


def _reject(tmp_path, text, plan=None, *, model_height_mm=None):
    with pytest.raises(OperationError, match="slicing_browser_output") as exc:
        _inspect(tmp_path, text, plan, model_height_mm=model_height_mm)
    assert exc.value.kind == ErrorKind.UNPROCESSABLE


@pytest.fixture
def recessed_plate(tmp_path, monkeypatch):
    folder, content = browser_bundle(tmp_path, monkeypatch)
    preset = json.loads(content[OTHER])
    preset["machine"].update(
        bed_exclude_area=[],
        bed_exclude_volumes="0..6;80x0,80x10,100x20,120x10,120x0",
        extruder_offset=["0x0"],
        printable_area=["0x0", "200x0", "200x180", "0x180"],
        printable_height="165",
    )
    content[OTHER] = json.dumps(preset).encode()
    file = folder / OTHER
    file.write_bytes(content[OTHER])
    trust_bundle(monkeypatch, content)
    data = _plan(M1).model_dump(mode="json")
    data["profile"]["bed"]["exclusions"] = [
        {"left": -20, "front": -90, "right": 20, "back": -70}
    ]
    text = browser_program(monkeypatch, M1).replace(
        "G1 X100 Y100 F5000",
        "G1 X115 Y18 F5000\nG1 Z.6\nG1 X100 Y100 F5000",
    )
    return text, SlicePlan.model_validate(data), file


@pytest.fixture
def trimmed_top(monkeypatch):
    return (
        browser_program(monkeypatch, M1)
        .replace("max_z_height: 0.2", "max_z_height: 0.4")
        .replace("total layers count = 1", "total layers count = 2")
    )


@pytest.fixture
def intermediate(monkeypatch):
    data = _plan(M1).model_dump(mode="json")
    data["configuration"]["settings"]["enable_support"] = True
    paths = (
        "G1 X125 Y100 E.4\n"
        ";LAYER_CHANGE\n;Z:0.3\n;HEIGHT:0.1\nG1 Z.3\n;TYPE:Support\nG1 X110 Y100 E.2\n"
        ";LAYER_CHANGE\n;Z:0.4\n;HEIGHT:0.1\nG1 Z.4\n;TYPE:Outer wall\nG1 X125 Y100 E.4"
    )
    text = (
        browser_program(monkeypatch, M1)
        .replace("max_z_height: 0.2", "max_z_height: 0.4")
        .replace("total layer number: 1", "total layer number: 3")
        .replace("total layers count = 1", "total layers count = 4")
        .replace("enable_support = 0", "enable_support = 1")
        .replace(DEPOSIT, paths)
    )
    return text, SlicePlan.model_validate(data)


class TestBrowserOutput:
    @pytest.mark.parametrize("machine", [X1, M1])
    def test_accepts_the_two_pinned_dialects(self, tmp_path, monkeypatch, machine):
        program = browser_program(monkeypatch, machine)
        outcome = _inspect(tmp_path, program, _plan(machine))
        result = outcome.result
        assert result.sha256 == program_digest(program)
        assert result.seconds == 120
        assert result.layers == 1
        assert result.grams == (0.10 if machine == M1 else 0.34)
        assert result.filament_cost == (0.0 if machine == M1 else 0.01)
        assert result.cost.currency == "USD"
        assert result.warnings == ("browser_output_unverified",)
        effective = outcome.effective_settings
        assert effective["client_reported"] is True
        assert effective["machine"]["name"] == PROFILE.machine
        assert effective["filament"]["name"] == PROFILE.filament
        assert effective["process"]["name"] == PROFILE.process
        assert CONTROLS.items() <= effective["effective"].items()
        assert "private" not in json.dumps(effective)

    @pytest.mark.parametrize(
        ("section", "change"),
        [
            ("engine", {"execution": "server"}),
            ("engine", {"version": "wrong"}),
            ("engine", {"binary_sha256": "0" * 64}),
            ("engine", {"provider_sha256": None}),
            ("profile", {"sha256": "1" * 64}),
            ("profile", {"machine": "Different"}),
            ("profile", {"filament": "Other PLA"}),
            ("profile", {"nozzle_mm": 0.6}),
            ("profile", {"process": "Other"}),
            ("settings", {"expert": {"initial_layer_print_height": 0.22}}),
            ("object", {"overrides": {"wall_loops": 6}}),
        ],
        ids=[
            "execution",
            "version",
            "binary",
            "identity",
            "preset",
            "printer",
            "material",
            "nozzle",
            "process",
            "expert",
            "overrides",
        ],
    )
    def test_requires_the_selected_runtime(self, tmp_path, program, section, change):
        data = _plan(X1).model_dump(mode="json")
        config = data["configuration"]
        if section == "object":
            config["objects"][0].update(change)
        elif section == "settings":
            config["settings"].update(change)
        else:
            data[section].update(change)
        config["profile_sha256"] = data["profile"]["sha256"]
        _reject(tmp_path, program, SlicePlan.model_validate(data))

    @pytest.mark.parametrize("name", list(CONTROLS))
    @pytest.mark.parametrize("mode", ["change", "repeat", "remove"])
    def test_matches_every_selected_control(self, tmp_path, program, name, mode):
        line = f"; {name} = {CONTROLS[name]}\n"
        replacement = {
            "change": f"; {name} = wrong\n",
            "repeat": line + line,
            "remove": "",
        }
        _reject(tmp_path, program.replace(line, replacement[mode]))

    @pytest.mark.parametrize(
        "line", ["; post_process = untrusted", "; print_host = private", "; custom = 1"]
    )
    def test_enforces_the_static_preset_fingerprint(self, tmp_path, program, line):
        _reject(tmp_path, program.replace("; post_process = ", line))

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("HEADER_BLOCK_START", "OTHER_BLOCK_START"),
            ("2.5.0-dev", "another"),
            ("; CONFIG_BLOCK_END", "; CONFIG_BLOCK_END\n; CONFIG_BLOCK_START"),
            ("; EXECUTABLE_BLOCK_START", "not a command"),
            ("; EXECUTABLE_BLOCK_END", ""),
            ("; filament cost = 0.01\n", "; filament cost = 0.01"),
            ("G90", "G90\r"),
            ("M83", "M83\0"),
            ("M83", "M83\n; " + "x" * 65536),
        ],
        ids=[
            "header",
            "generator",
            "nested",
            "unexpected",
            "incomplete",
            "unterminated",
            "cr",
            "nul",
            "oversize-line",
        ],
    )
    def test_rejects_noncanonical_blocks(self, tmp_path, program, before, after):
        _reject(tmp_path, program.replace(before, after))

    @pytest.mark.parametrize(
        "case", ["missing", "link", "fifo", "directory", "empty", "large", "changed"]
    )
    def test_binds_the_complete_staged_bytes(self, tmp_path, program, case):
        path = tmp_path / "untrusted.gcode"
        if case == "link":
            target = tmp_path / "other.gcode"
            target.write_text(program)
            path.symlink_to(target)
        elif case == "fifo":
            os.mkfifo(path)
        elif case == "directory":
            path.mkdir()
        elif case == "empty":
            path.touch()
        elif case == "large":
            with path.open("wb") as stream:
                stream.truncate(64 * 1024**2 + 1)
        elif case == "changed":
            path.write_text(program.replace("08:09:10", "08:09:11"))
        with pytest.raises(OperationError, match="slicing_browser_output") as exc:
            browser_output.inspect(
                path, _plan(X1), program_digest(program), cancelled=lambda: False
            )
        assert exc.value.kind == ErrorKind.UNPROCESSABLE
        assert str(tmp_path) not in str(exc.value)

    @pytest.mark.parametrize("start", [True, False], ids=["before", "during"])
    def test_observes_cancellation_during_inspection(self, tmp_path, program, start):
        answers = iter([start, True])
        text = program.replace("G90", "\n" * 300_000 + "G90")
        with pytest.raises(OperationCancelled):
            _inspect(tmp_path, text, cancelled=lambda: next(answers, True))

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (DEPOSIT, "; total layer number: 7\n" + DEPOSIT),
            (DEPOSIT, "; filament used [g] = 12.30\n" + DEPOSIT),
            ("G90", "G90\nG1 X257 Y40 E10"),
            (MARKER, "G0 X25 E42\n" + MARKER),
            (DEPOSIT, "M30 filename.gcode\n" + DEPOSIT),
            (DEPOSIT, "RUN_SHELL_COMMAND CMD=other\n" + DEPOSIT),
            (DEPOSIT, ";@pause\n" + DEPOSIT),
            (DEPOSIT, "M112\n" + DEPOSIT),
            (DEPOSIT, "M104 S300\n" + DEPOSIT),
            (DEPOSIT, "G91\n" + DEPOSIT),
            (DEPOSIT, "M82\n" + DEPOSIT),
            (DEPOSIT, DEPOSIT + " M112"),
            (DEPOSIT, "M624 /wAAAAAAAAA=\n" + DEPOSIT),
            ("G1 Z98.2", "G1 Z98.2\nG1 X10 E5"),
            ("; filament cost = 0.01", "; filament cost = 0.01\nM112"),
        ],
        ids=[
            "shadow-layer-count",
            "shadow-estimate",
            "startup",
            "before-marker",
            "file",
            "host",
            "directive",
            "halt",
            "thermal",
            "relative",
            "absolute-e",
            "inline",
            "mask",
            "shutdown",
            "tail",
        ],
    )
    def test_rejects_unauthorized_instructions(self, tmp_path, program, before, after):
        _reject(tmp_path, program.replace(before, after))

    @pytest.mark.parametrize(
        "move",
        [
            "G1 X60 Y100 F5000\nG1 X100 Y100 F5000\n" + DEPOSIT,
            "G1 F.001\n" + DEPOSIT,
            "G3 X100 Y100 I-60 J.1 E.0001\n" + DEPOSIT,
            "G1 X257 Y100 E1",
            "G1 X60 Y100 E1",
            "G3 X100 Y100 I-80 J0 E1",
            "G2 X100 Y100 I-10 J0 E1",
            "G3 X125 Y100 I1 J2 E1",
            "G1 X125 Y100 E4110",
            "G1 X100.1 Y100 E1",
            "G1 X125 Y100 E1 E2",
            "G1 E30\n" + DEPOSIT,
            "G1 E-10\n" + DEPOSIT,
            "G1 F90000\n" + DEPOSIT,
            "G92 X-80\n" + DEPOSIT,
            "G1 Z260\n" + DEPOSIT,
            "G1 X-50 Y30\n" + DEPOSIT,
            "G1 XNaN Y100 E1",
        ],
        ids=[
            "excluded-travel",
            "slow",
            "floating-full-circle",
            "bed",
            "crossing",
            "full-circle",
            "excluded-arc",
            "arc-radius",
            "unreported",
            "short",
            "duplicate",
            "stationary",
            "retract",
            "feed",
            "reset",
            "height",
            "travel",
            "non-finite",
        ],
    )
    def test_protects_printable_motion(self, tmp_path, program, move):
        _reject(tmp_path, program.replace(DEPOSIT, move))

    @pytest.mark.parametrize(
        "case",
        ["missing", "name", "id", "copy", "additional", "polygon", "object_command"],
    )
    def test_verifies_all_requested_objects(self, tmp_path, monkeypatch, case):
        program = browser_program(monkeypatch, M1)
        data = _plan(M1).model_dump(mode="json")
        if case == "additional":
            objects = data["configuration"]["objects"]
            objects.append({**objects[0], "x": 40})
        else:
            before, after = {
                "missing": ("; printing object object-1.stl id:0 copy 0", "; no item"),
                "name": ("object-1.stl", "unlisted.stl"),
                "id": ("id:0", "id:1"),
                "copy": ("copy 0", "copy 1"),
                "polygon": ("[[94,80]", "[[-1,80]"),
                "object_command": (
                    "EXCLUDE_OBJECT_START NAME=object-1",
                    "EXCLUDE_OBJECT_START NAME=object-2",
                ),
            }[case]
            program = program.replace(before, after)
        _reject(tmp_path, program, SlicePlan.model_validate(data))

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (MARKER, ""),
            (MARKER, MARKER + "\n; Z_HEIGHT: 0.1\n; LAYER_HEIGHT: 0.1\n" + MARKER),
            ("; Z_HEIGHT: 0.2", "; Z_HEIGHT: 0.3"),
            ("; LAYER_HEIGHT: 0.2", "; LAYER_HEIGHT: 9.0"),
            ("; max_z_height: 0.2", "; max_z_height: 0.4"),
            ("total layer number: 1", "total layer number: 2"),
            ("G1 Z.2", "G1 Z.4"),
        ],
        ids=["missing", "empty", "layer", "thickness", "max-z", "count", "wrong-plane"],
    )
    def test_reconciles_layer_geometry(self, tmp_path, program, before, after):
        _reject(tmp_path, program.replace(before, after))

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("estimated time: 2m", "estimated time: 3h"),
            ("estimated time: 2m", "estimated time: 2m garbage"),
            ("M73 P100 R0", "M73 P99 R0"),
            ("[mm] = 110.71", "[mm] = 140.71"),
            ("[cm3] = 0.27", "[cm3] = 3.27"),
            ("[g] = 0.34", "[g] = 3.34"),
            ("cost = 0.01", "cost = 1.01"),
            ("filament_density: 1.26", "filament_density: 1.24"),
        ],
        ids=[
            "duration",
            "trailing",
            "progress",
            "extrusion",
            "volume",
            "mass",
            "cost",
            "density",
        ],
    )
    def test_reconciles_estimates(self, tmp_path, program, before, after):
        _reject(tmp_path, program.replace(before, after))

    @pytest.mark.parametrize(
        ("machine", "before", "after"),
        [
            (X1, "G29 A X90 Y80 I40 J30", "G29 A"),
            (M1, PROBE, "PRINT_START"),
            (X1, "I40 J30", "I350 J30"),
            (X1, "Y80 I40", "Y-20 I40"),
            (X1, "Z100.2 F600", "Z200 F600"),
            (M1, "BED=35", "BED=123"),
            (M1, "MESH_MIN=90", "MESH_MIN=135"),
            (M1, "PROBE_COUNT=4,4", "PROBE_COUNT=400,4"),
        ],
        ids=[
            "empty-x1",
            "empty-m1",
            "width",
            "front",
            "lift",
            "bed-temperature",
            "mesh",
            "grid",
        ],
    )
    def test_validates_bounded_calibration_fields(
        self, tmp_path, monkeypatch, machine, before, after
    ):
        program = browser_program(monkeypatch, machine)
        _reject(tmp_path, program.replace(before, after), _plan(machine))

    def test_admits_a_provably_clear_notch_travel(self, tmp_path, recessed_plate):
        text, plan, _ = recessed_plate
        outcome = _inspect(tmp_path, text, plan)
        assert outcome.result.grams == 0.1
        assert outcome.result.sha256 == program_digest(text)

    @pytest.mark.parametrize("case", ["fall", "cross", "missing", "changed"])
    def test_protects_the_front_recess_during_low_travel(
        self, tmp_path, recessed_plate, case
    ):
        text, plan, file = recessed_plate
        if case == "fall":
            text = text.replace("Y18 F5000", "Y8 F5000\nG1 Z.6\nG1 Z7")
        elif case == "cross":
            text = text.replace("Y18 F5000\nG1 Z.6", "Y18 F5000\nG1 Z.6\nG1 X85 Y18")
        elif case == "changed":
            file.write_bytes(file.read_bytes() + b" ")
        else:
            file.unlink()
        _reject(tmp_path, text, plan)

    def test_accepts_xy_plane_selection_for_fitted_arcs(self, tmp_path, monkeypatch):
        text = browser_program(monkeypatch, M1).replace(
            DEPOSIT, "G17\nG3 X125 Y100 I12.5 J0 E1"
        )
        result = _inspect(tmp_path, text, _plan(M1)).result
        assert result.grams == 0.10
        assert result.sha256 == program_digest(text)

    def test_records_the_verified_empty_top_layer(self, tmp_path, trimmed_top):
        outcome = _inspect(tmp_path, trimmed_top, _plan(M1), model_height_mm=0.31)
        assert outcome.result.layers == 1
        assert outcome.effective_settings["browser_report"] == {
            "planned_layers": 2,
            "deposited_layers": 1,
            "reported_max_z_mm": 0.4,
            "last_deposition_z_mm": 0.2,
            "intermediate_support_layers": 0,
        }

    @pytest.mark.parametrize(
        "case", ["missing", "short", "tall", "nan", "footer", "surplus", "gap"]
    )
    def test_rejects_unproven_planned_heights(self, tmp_path, trimmed_top, case):
        height = {"missing": None, "short": 0.2, "tall": 0.6, "nan": float("nan")}.get(
            case, 0.31
        )
        if case == "footer":
            trimmed_top = trimmed_top.replace(
                "total layers count = 2", "total layers count = 1"
            )
        if case == "surplus":
            trimmed_top = trimmed_top.replace("max_z_height: 0.4", "max_z_height: 0.2")
            height = 0.2
        if case == "gap":
            trimmed_top = trimmed_top.replace("max_z_height: 0.4", "max_z_height: 0.6")
            height = 0.6
        _reject(tmp_path, trimmed_top, _plan(M1), model_height_mm=height)

    def test_counts_physically_printed_intermediate_support_layers(
        self, tmp_path, intermediate
    ):
        text, plan = intermediate
        outcome = _inspect(tmp_path, text, plan, model_height_mm=0.4)
        assert outcome.result.layers == 3
        assert (
            outcome.effective_settings["browser_report"]["intermediate_support_layers"]
            == 1
        )
        assert outcome.effective_settings["browser_report"]["planned_layers"] == 4

    @pytest.mark.parametrize(
        "case", ["model", "height", "disabled", "count", "missing"]
    )
    def test_rejects_an_unexplained_extra_support_layer(
        self, tmp_path, intermediate, case
    ):
        text, plan = intermediate
        height = 0.4
        if case == "model":
            text = text.replace(";TYPE:Support", ";TYPE:Inner wall")
        elif case == "height":
            height = 0.8
        elif case == "disabled":
            text = text.replace("enable_support = 1", "enable_support = 0")
            plan = _plan(M1)
        elif case == "count":
            text = text.replace("total layers count = 4", "total layers count = 5")
        else:
            height = None
        _reject(tmp_path, text, plan, model_height_mm=height)

    @pytest.mark.parametrize("role", ["printed", "stray"])
    def test_tracks_modal_support_roles_between_layers(
        self, tmp_path, intermediate, role
    ):
        text, plan = intermediate
        text = text.replace(";TYPE:Support\n", "")
        first = "G1 X125 Y100 E.4"
        feature = ";TYPE:Support interface"
        if role == "stray":
            text = text.replace(first, first + "\n" + feature, 1)
            _reject(tmp_path, text, plan, model_height_mm=0.4)
        else:
            text = text.replace(first, feature + "\n" + first, 1)
            outcome = _inspect(tmp_path, text, plan, model_height_mm=0.4)
            assert outcome.result.layers == 3

    def test_refuses_missing_model_levels_between_supports(
        self, tmp_path, intermediate
    ):
        text, plan = intermediate
        corrupted = (
            text.replace("max_z_height: 0.4", "max_z_height: 0.6")
            .replace("total layer number: 3", "total layer number: 4")
            .replace(";Z:0.4\n;HEIGHT:0.1\nG1 Z.4", ";Z:0.6\n;HEIGHT:0.1\nG1 Z.6")
            .replace(
                "G1 X110 Y100 E.2",
                "G1 X110 Y100 E.1\n;LAYER_CHANGE\n;Z:0.5\n;HEIGHT:0.2\n"
                "G1 Z.5\n;TYPE:Support\nG1 X115 Y100 E.1",
            )
        )
        _reject(tmp_path, corrupted, plan, model_height_mm=0.6)

    @pytest.mark.parametrize("machine", [X1, M1])
    @pytest.mark.parametrize(
        "descent",
        ["G1 Z.1\nG1 X105 Y100", "G1 X105 Y100 Z.1 F360", "G3 Z.1 I2 J0 P1 F360"],
        ids=["vertical", "diagonal", "helical"],
    )
    def test_rejects_descent_through_a_deposited_layer(
        self, tmp_path, monkeypatch, machine, descent
    ):
        text = browser_program(monkeypatch, machine).replace(
            DEPOSIT, f"{DEPOSIT}\nG1 Z.8\n{descent}\nG1 Z.2"
        )
        _reject(tmp_path, text, _plan(machine))

    @pytest.mark.parametrize(
        ("move", "dip"),
        [("G1 Z.3", "G1 Z.1"), ("G1 Z.4", "G1 Z.2")],
        ids=["model", "support"],
    )
    def test_keeps_clearance_across_layer_changes(
        self, tmp_path, intermediate, move, dip
    ):
        text, plan = intermediate
        text = text.replace(move, dip + "\n" + move)
        _reject(tmp_path, text, plan, model_height_mm=0.4)

    @pytest.mark.parametrize("machine", [X1, M1])
    @pytest.mark.parametrize(
        "lift", ["G1 Z.8", "G3 Z.8 I2 J0 P1 F360"], ids=["linear", "helical"]
    )
    def test_accepts_hops_back_to_the_printed_plane(
        self, tmp_path, monkeypatch, machine, lift
    ):
        text = browser_program(monkeypatch, machine).replace(
            DEPOSIT,
            f"G1 X125 Y100 E.5\n{lift}\nG1 X110 Y100 F5000\nG1 Z.2\nG1 F1200\nG1 X125 Y100 E.5",
        )
        result = _inspect(tmp_path, text, _plan(machine)).result
        assert result.layers == 1
        assert result.grams == (0.10 if machine == M1 else 0.34)
        assert result.sha256 == program_digest(text)

    @pytest.mark.parametrize(
        "variant",
        [
            "stationary-layer",
            "orphan",
            "repeated",
            "excess",
            "retraction",
            "other-machine",
        ],
    )
    def test_rejects_unproven_stationary_extrusion(
        self, tmp_path, monkeypatch, variant
    ):
        machine = M1 if variant == "other-machine" else X1
        text = browser_program(monkeypatch, machine)
        residual = "G1 X100 Y100 E.00002\n"
        arc = "G2 X125 Y100 I12.5 J0 E1"
        if variant == "stationary-layer":
            replacement = "G1 X100 Y100 E.00015\n" * 10_000
            text = text.replace("110.71", "111.21")
        elif variant == "orphan":
            replacement = DEPOSIT + "\nG1 X125 Y100 E.00002"
        elif variant == "repeated":
            replacement = residual * 2 + arc
        elif variant == "excess":
            replacement = "G1 X100 Y100 E.00015\n" + arc
        elif variant == "retraction":
            replacement = (
                residual + "G2 X125 Y100 I12.5 J0 E-.25\nG1 E.25\nG1 X100 Y100 E1"
            )
        else:
            replacement = residual + arc
        _reject(tmp_path, text.replace(DEPOSIT, replacement), _plan(machine))

    def test_accepts_a_rounded_start_only_with_a_real_fitted_arc(
        self, tmp_path, program
    ):
        text = program.replace(
            DEPOSIT, "G1 X100 Y100 E.00002\nG2 X125 Y100 I12.5 J0 E1"
        )
        result = _inspect(tmp_path, text).result
        assert result.layers == 1
        assert result.grams == 0.34
        assert result.sha256 == program_digest(text)

    @pytest.mark.parametrize(
        "path",
        ["G1 X100.000001 Y100 E.00015", "G3 X100 Y100 I.000001 J0 E.00015"],
        ids=["linear", "arc"],
    )
    def test_rejects_disproportionate_extrusion_along_micro_paths(
        self, tmp_path, program, path
    ):
        _reject(tmp_path, program.replace(DEPOSIT, path + "\n" + DEPOSIT))

    def test_accepts_a_full_circular_deposition(self, tmp_path, program):
        text = program.replace(DEPOSIT, "G2 X100 Y100 I12.5 J0 E1")
        result = _inspect(tmp_path, text).result
        assert result.layers == 1
        assert result.grams == 0.34

    @pytest.mark.parametrize("machine", [X1, M1])
    def test_rejects_a_one_second_estimate_for_four_hundred_millimetres(
        self, tmp_path, monkeypatch, machine
    ):
        text = browser_program(monkeypatch, machine)
        text = (
            text.replace("1m 50s", "1s")
            .replace("2m\n", "1s\n")
            .replace("10s\n", "1s\n")
            .replace("M73 P0 R2", "M73 P0 R0")
            .replace("G1 F1200", "G1 F60")
            .replace(DEPOSIT, "G1 X180 Y100 E.2\nG1 X20 Y100 E.4\nG1 X180 Y100 E.4")
        )
        _reject(tmp_path, text, _plan(machine))

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (DEPOSIT, "G1 X230 Y100 F60\nG1 X100 Y100\nG1 F1200\n" + DEPOSIT),
            (DEPOSIT, "G1 F60\nG2 X100 Y100 I25 J0 E1"),
            (DEPOSIT, "G3 Z.6 I25 J0 P1 F60\nG1 Z.2\nG1 F1200\n" + DEPOSIT),
            (DEPOSIT, "G1 Z100 F60\nG1 Z.2\nG1 F1200\n" + DEPOSIT),
            (DEPOSIT, "G1 F30\n" + "G1 E-.4\nG1 E.4\n" * 100 + "G1 F1200\n" + DEPOSIT),
            ("G1 X100 Y100 F5000", "G1 X100 Y100"),
            ("1m 50s", "1s"),
        ],
        ids=[
            "travel",
            "circle",
            "helix",
            "vertical",
            "retraction",
            "missing-feed",
            "model-time",
        ],
    )
    def test_accounts_for_the_complete_motion_duration(
        self, tmp_path, program, before, after
    ):
        _reject(tmp_path, program.replace(before, after))

    def test_permits_whole_second_rounding(self, tmp_path, program):
        text = (
            program.replace("1m 50s", "3s")
            .replace("2m\n", "3s\n")
            .replace("10s\n", "3s\n")
            .replace("M73 P0 R2", "M73 P0 R0")
        )
        result = _inspect(tmp_path, text).result
        assert result.seconds == 3
