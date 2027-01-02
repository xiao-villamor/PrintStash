"""The local runner gets a closed request. Only its matching complete output may escape."""

import errno
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models.types import SliceStage
from app.modules.slicing import provider
from app.schemas.slicing import SlicePlan
from tests.factories.meshes import box_stl
from tests.factories.slicing import CONFIG, RUNNER, slice_plan


@pytest.fixture(params=["link", "copy"])
def publication_method(request, monkeypatch):
    if request.param == "copy":
        monkeypatch.setattr(
            os, "link", Mock(side_effect=PermissionError(errno.EPERM, "no links"))
        )


@pytest.fixture
def runner(tmp_path):
    def configure(fault: str | None = None):
        config = tmp_path / "profile catalog.json"
        catalog = json.loads(CONFIG.read_bytes())
        config.write_text(json.dumps({**catalog, "fault": fault}))
        _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(config))
        return config

    configure()
    return configure


@pytest.fixture
def plate(tmp_path):
    mesh = box_stl(10, 12, 16)
    model = tmp_path / "model ; untrusted.stl"
    model.write_bytes(mesh)
    plan = slice_plan(1, 2, 3, hashlib.sha256(mesh).hexdigest())
    directory = tmp_path / "work"
    directory.mkdir()
    return plan, model, {}, directory


@pytest.fixture
def project(plate, tmp_path):
    plan, model, _, directory = plate
    data = plan.model_dump(mode="json")
    extras = {}
    for i in range(1, 4):
        token = f"{i:032x}"
        mesh = box_stl(i, 2, 3)
        path = tmp_path / f"local-{i}.stl"
        path.write_bytes(mesh)
        extras[token] = path
        data["extras"].append(
            {
                "token": token,
                "sha256": hashlib.sha256(mesh).hexdigest(),
                "size_bytes": len(mesh),
                "filename": path.name,
            }
        )
    config = data["configuration"]
    pose = config["objects"][0]
    config["plate_number"] = 6
    config["objects"] = [
        {**pose, "source": index, "x": offset * 10}
        for offset, index in enumerate((3, 0, 1, 3))
    ]
    config["other_plates"] = [
        {
            "number": 2,
            "settings": {**config["settings"], "wall_loops": 7},
            "objects": [pose, {**pose, "source": 2, "x": 999}],
        }
    ]
    return SlicePlan.model_validate(data), model, extras, directory


class TestCatalog:
    def test_reads_the_operator_catalog(self, runner):
        catalog = provider.catalog()

        assert catalog.profiles[0].machine_model == "Test printer"
        assert catalog.profiles[0].defaults.layer_height == 0.2

    @pytest.mark.parametrize(
        "heights", [[], [0.2, 0.2], [0.16], [0.2, 0.16], [0.2, 0.31]]
    )
    def test_refuses_unusable_nozzle_heights(self, runner, heights):
        config = runner()
        data = json.loads(config.read_bytes())
        data["profiles"][0]["layer_heights_mm"] = heights
        config.write_text(json.dumps(data))
        with pytest.raises(OperationError, match="slicing_unavailable"):
            provider.catalog()

    def test_lists_only_supported_heights_for_the_nozzle(self, runner):
        config = runner()
        data = json.loads(config.read_bytes())
        data["profiles"][0]["layer_heights_mm"] = [0.2, 0.24]
        config.write_text(json.dumps(data))
        assert provider.catalog().profiles[0].layer_heights_mm == (0.2, 0.24)

    def test_shares_catalog_discovery(self, runner):
        config = runner("count")
        first = provider.engines()
        second = provider.discovery()

        assert first.engines == (second.identity,)
        assert (config.parent / "calls").read_text() == "catalog\n"

        provider.catalog()
        assert (config.parent / "calls").read_text() == "catalog\ncatalog\n"

    @pytest.mark.parametrize("fault", ["malformed", "oversized"])
    def test_refuses_unusable_discovery(self, runner, fault):
        runner(fault)

        with pytest.raises(OperationError, match="slicing_unavailable"):
            provider.catalog()


class TestSlicePlate:
    def test_runs_only_the_selected_plate(self, runner, project):
        config = runner("capture_request")
        plan, _, extras, _ = project
        original = plan.model_dump_json()
        provider.validate_plate(*project)
        extras[plan.extras[1].token].unlink()
        outcome = provider.slice_plate(
            *project, cancelled=lambda: False, progress=lambda _: None
        )

        observed = json.loads((config.parent / "validate.json").read_bytes())
        assert json.loads((config.parent / "slice.json").read_bytes()) == observed
        assert observed["stls"] == ["extra-1.stl", "extra-2.stl", "model.stl"]
        request = observed["request"]
        assert request["extra_sha256"] == [plan.extras[0].sha256, plan.extras[2].sha256]
        assert [obj["source"] for obj in request["objects"]] == [2, 0, 1, 2]
        assert [obj["x"] for obj in request["objects"]] == [0, 10, 20, 30]
        assert request["settings"] == plan.configuration.settings.model_dump(
            mode="json"
        )
        assert "other_plates" not in request
        assert outcome.effective_settings["effective"] == request["settings"]
        assert plan.model_dump_json() == original

    @pytest.mark.parametrize("source", [0, 2], ids=["artifact", "passive_local_file"])
    def test_rejects_an_oversized_sibling_before_queuing(self, runner, project, source):
        config = runner("capture_request")
        plan, model, extras, directory = project
        data = plan.model_dump(mode="json")
        sibling = data["configuration"]["other_plates"][0]
        pose = sibling["objects"][0]
        sibling["objects"] += [{**pose, "source": source}] * 14
        box = box_stl(5, 6, 7)
        mesh = box[:80] + (150_000).to_bytes(4, "little") + box[84:134] * 150_000
        digest = hashlib.sha256(mesh).hexdigest()
        if source:
            receipt = data["extras"][source - 1]
            receipt.update(sha256=digest, size_bytes=len(mesh))
            extras[receipt["token"]].write_bytes(mesh)
        else:
            model.write_bytes(mesh)
            data["source_sha256"] = digest
        with pytest.raises(OperationError, match="slicing_invalid_plate"):
            provider.validate_plate(
                SlicePlan.model_validate(data), model, extras, directory
            )

        assert not (config.parent / "validate.json").exists()
        assert list(directory.iterdir()) == []

    def test_counts_only_well_formed_ascii_meshes_on_other_plates(
        self, runner, project
    ):
        plan, model, extras, directory = project
        data = plan.model_dump(mode="json")
        receipt = data["extras"][1]
        path = extras[receipt["token"]]
        for body in (
            b"outer loop\nvertex 0 0 0\nvertex 0 1 0\nvertex 1 0 0\nendloop",
            b"outer loop",
        ):
            mesh = (
                b"solid part\nfacet normal 0 0 1\n"
                + body
                + b"\nendfacet\nendsolid part\n"
            )
            receipt.update(
                sha256=hashlib.sha256(mesh).hexdigest(), size_bytes=len(mesh)
            )
            path.write_bytes(mesh)
            if b"endloop" in body:
                provider.validate_plate(
                    SlicePlan.model_validate(data), model, extras, directory
                )
            else:
                with pytest.raises(OperationError, match="slicing_invalid_source"):
                    provider.validate_plate(
                        SlicePlan.model_validate(data), model, extras, directory
                    )

    @pytest.mark.parametrize("unknown", [False, True], ids=["missing", "unknown"])
    def test_requires_every_staged_token_even_for_passive_meshes(
        self, runner, project, unknown
    ):
        config = runner("capture_request")
        plan, _, extras, _ = project
        inactive = extras.pop(plan.extras[1].token)
        extras.update({"f" * 32: inactive} if unknown else {})

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            provider.validate_plate(*project)

        assert not (config.parent / "validate.json").exists()

    def test_identifies_conflicting_layer_counts(self, runner, plate):
        runner("layer_mismatch")

        with pytest.raises(OperationError, match="slicing_layer_mismatch"):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not (plate[-1] / "plate.gcode").exists()

    def test_identifies_unsupported_stl_color(self, runner, plate):
        runner("unsupported_color")

        with pytest.raises(OperationError, match="slicing_unsupported_color"):
            provider.validate_plate(*plate)

    @pytest.mark.usefixtures("publication_method")
    def test_preserves_the_terminal_travel_warning(self, runner, plate):
        runner("terminal_travel")
        plan, *inputs = plate
        approved = plan.model_copy(update={"warnings": ("import_settings",)})

        outcome = provider.slice_plate(
            approved, *inputs, cancelled=lambda: False, progress=lambda _: None
        )

        assert outcome.result.warnings == ("import_settings", "travel_only_last_layer")
        assert approved.warnings == ("import_settings",)

    @pytest.mark.usefixtures("publication_method")
    def test_returns_matching_output(self, runner, plate, monkeypatch):
        monkeypatch.setenv("VAULT_JWT_SECRET", "must-be-absent")
        stages = []

        outcome = provider.slice_plate(
            *plate, cancelled=lambda: False, progress=stages.append
        )

        assert stages == [SliceStage.SLICING, SliceStage.CHECKING]
        assert (
            outcome.result.sha256
            == hashlib.sha256((plate[-1] / "plate.gcode").read_bytes()).hexdigest()
        )
        assert outcome.effective_settings["effective"] == plate[
            0
        ].configuration.settings.model_dump(mode="json")
        assert outcome.result.seconds == 1200
        assert outcome.result.grams == 10
        assert outcome.result.cost.total is None

    @pytest.mark.usefixtures("publication_method")
    @pytest.mark.parametrize("symlink", [False, True])
    def test_preserves_an_existing_plate(self, runner, plate, symlink):
        destination = plate[-1] / "plate.gcode"
        if symlink:
            target = plate[-1] / "other.gcode"
            target.write_bytes(b"existing")
            destination.symlink_to(target)
        else:
            destination.write_bytes(b"existing")

        with pytest.raises(FileExistsError):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert destination.is_symlink() == symlink
        assert destination.read_bytes() == b"existing"

    @pytest.mark.parametrize(
        "fault",
        [
            "failed",
            "link",
            "missing",
            "settings",
            "binary_sha256",
            "profile_sha256",
            "sha256",
            "version",
            "grams",
            "private_warning",
            "no_printed_layer",
        ],
    )
    def test_refuses_unreliable_output(self, runner, plate, fault):
        runner(fault)

        with pytest.raises(OperationError, match="slicing_failed"):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not (plate[-1] / "plate.gcode").exists()

    def test_refuses_changed_bytes(self, runner, plate):
        plate[1].write_bytes(box_stl(11, 12, 16))

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not (plate[-1] / "plate.gcode").exists()

    def test_cancels_the_active_process(self, runner, plate):
        runner("hang")
        directory: Path = plate[-1]

        def started():
            return any(directory.rglob("start"))

        with pytest.raises(OperationError, match="slicing_cancelled"):
            provider.slice_plate(*plate, cancelled=started, progress=lambda _: None)

        assert list(directory.iterdir()) == []


@pytest.fixture
def painted_plate(plate):
    plan, source, extras, work = plate
    data = plan.model_dump(mode="json")
    data["engine"]["capabilities"] = ["multicolor", "color_paint"]
    config = data["configuration"]
    primary = {
        "color": "#EE0000",
        "profile_id": plan.profile.id,
        "profile_sha256": plan.profile.sha256,
    }
    config["filaments"] = [
        primary,
        {**primary, "color": "#123456", "supply": {"filament_profile_id": 91}},
    ]
    config["objects"][0]["colors"] = [{"first": 1, "last": 2, "filament": 2}]
    data["additional_materials"] = [
        {
            "feed": None,
            "filament": {
                "id": 91,
                "name": "Private spool",
                "material": "PLA",
                "cost_per_kg": 21,
            },
        }
    ]
    return SlicePlan.model_validate(data), source, extras, work


class TestAdvancedPlate:
    def test_sends_only_slicer_data_to_the_adapter(self, runner, painted_plate):
        config = runner("capture_request")
        plan, *_ = painted_plate
        provider.validate_plate(*painted_plate)
        outcome = provider.slice_plate(
            *painted_plate, cancelled=lambda: False, progress=lambda _: None
        )

        for action in ("validate", "slice"):
            observed = json.loads((config.parent / f"{action}.json").read_bytes())[
                "request"
            ]
            assert observed["filaments"] == [
                slot.model_dump(exclude={"supply"})
                for slot in plan.configuration.filaments
            ]
            assert observed["objects"][0]["colors"] == [
                {"first": 1, "last": 2, "filament": 2}
            ]
            assert "supply" not in json.dumps(observed)
            assert "Private spool" not in json.dumps(observed)
        assert outcome.result.filament_grams == (4, 6)
        assert outcome.result.cost.material is None
        slots = outcome.effective_settings["filaments"]
        assert isinstance(slots, list)
        assert isinstance(slots[1], dict)
        assert slots[1]["color"] == "#123456"

    @pytest.mark.parametrize(
        "fault",
        [
            "absent_weights",
            "extra_weights",
            "wrong_total",
            "negative_weight",
            "wrong_color",
            "empty_palette",
            "wrong_profile",
        ],
    )
    def test_rejects_mismatched_color_output(self, runner, painted_plate, fault):
        runner(fault)

        with pytest.raises(OperationError, match="slicing_failed"):
            provider.slice_plate(
                *painted_plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not (painted_plate[-1] / "plate.gcode").exists()

    def test_rejects_a_painted_face_outside_the_mesh(self, runner, project):
        plan, model, extras, work = project
        data = plan.model_dump(mode="json")
        plate = data["configuration"]["other_plates"][0]
        plate["settings"]["enable_support"] = True
        plate["objects"][1]["supports"] = [{"first": 2, "last": 12, "mode": "enforce"}]

        with pytest.raises(OperationError, match="slicing_invalid_plate"):
            provider.validate_plate(SlicePlan.model_validate(data), model, extras, work)


@pytest.fixture
def selected(plate, tmp_path):
    entries = []
    for key in ("primary", "desk"):
        home = tmp_path / key
        home.mkdir()
        runner = home / "runner executable"
        runner.write_bytes(RUNNER.read_bytes())
        runner.chmod(0o700)
        config = home / "profile.json"
        config.write_text(
            json.dumps(json.loads(CONFIG.read_bytes()) | {"fault": "capture_request"})
        )
        entries.append(
            {
                "id": key,
                "runner": str(runner),
                "config": str(config),
                "label": key.title(),
                "execution": "server" if key == "primary" else "desktop",
                "enabled": True,
            }
        )
    registration = tmp_path / "registry.json"
    registration.write_text(json.dumps({"providers": entries}))
    _overlay.update(slicing_providers=str(registration))
    plan, source, extras, work = plate
    data = plan.model_dump(mode="json")
    data["configuration"]["engine_id"] = "desk"
    data["engine"] = provider.catalog("desk").identity.model_dump(mode="json")
    return (SlicePlan.model_validate(data), source, extras, work), registration


class TestRegisteredExecution:
    def test_routes_to_the_admitted_provider(self, selected):
        plate, path = selected
        metadata = json.loads(path.read_bytes())
        metadata["providers"].reverse()
        metadata["providers"][1]["enabled"] = False
        path.write_text(json.dumps(metadata))

        provider.validate_plate(*plate)
        outcome = provider.slice_plate(
            *plate, cancelled=lambda: False, progress=lambda _: None
        )

        assert outcome.result.grams == 10
        for action in ("validate", "slice"):
            assert (path.parent / "desk" / f"{action}.json").exists()
            assert not (path.parent / "primary" / f"{action}.json").exists()

    @pytest.mark.parametrize(
        "change",
        ["config", "runner", "location", "mode", "disabled", "removed", "legacy"],
    )
    def test_rejects_replaced_provider(self, selected, change):
        plate, path = selected
        metadata = json.loads(path.read_bytes())
        current = metadata["providers"][1]
        if change in ("config", "runner"):
            target = Path(current[change])
            target.write_bytes(target.read_bytes() + b"\n")
        elif change == "location":
            current["config"] = metadata["providers"][0]["config"]
        elif change == "mode":
            current["execution"] = "container"
        elif change == "disabled":
            current["enabled"] = False
        elif change == "removed":
            metadata["providers"].pop()
        else:
            _overlay.update(
                slicing_providers="",
                slicing_config=str(CONFIG),
                slicing_runner=str(RUNNER),
            )
        path.write_text(json.dumps(metadata))

        with pytest.raises(OperationError, match="slicing_stale"):
            provider.validate_plate(*plate)
        with pytest.raises(OperationError, match="slicing_stale"):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not list(path.parent.glob("*/validate.json"))
        assert not list(path.parent.glob("*/slice.json"))
        assert not (plate[-1] / "plate.gcode").exists()

    def test_prevents_legacy_alias_takeover(self, plate, selected):
        _, path = selected
        metadata = json.loads(path.read_bytes())
        metadata["providers"][0]["id"] = "orca"
        path.write_text(json.dumps(metadata))

        with pytest.raises(OperationError, match="slicing_stale"):
            provider.slice_plate(
                *plate, cancelled=lambda: False, progress=lambda _: None
            )

        assert not (path.parent / "primary/slice.json").exists()

    def test_rechecks_identity_before_publication(self, selected):
        plate, path = selected

        def progress(stage):
            if stage == SliceStage.CHECKING:
                config = path.parent / "desk/profile.json"
                config.write_bytes(config.read_bytes() + b"\n")

        with pytest.raises(OperationError, match="slicing_stale"):
            provider.slice_plate(*plate, cancelled=lambda: False, progress=progress)
        assert not (plate[-1] / "plate.gcode").exists()
