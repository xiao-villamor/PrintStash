"""An assistant may prepare a private slice. Only an operator may publish it."""

import hashlib
import io
import json
from dataclasses import dataclass
from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    File,
    FileType,
    PrinterRole,
    PrintJob,
    SliceRequest,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.slicing import staging
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e.mcp_helpers import mcp_caller
from tests.factories import (
    build_collection,
    build_file,
    build_material_slot,
    build_model,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.meshes import box_stl
from tests.factories.ops import build_filament_profile, build_printer_profile
from tests.factories.printers import build_printer_tool
from tests.factories.slicing import CONFIG, ENGINE, PROFILE, RUNNER
from tests.factories.slicing_browser import PRESET, browser_bundle
from tests.factories.storage import store_owned_bytes
from tests.paths import FIXTURES_DIR

_READ = ("read",)
_WRITE = (*_READ, "upload")
_WORKSHOP = (*_WRITE, "printers:read")
_POSE = {"source": 0, "x": 0, "y": 0, "rx": 0, "ry": 0, "rz": 0, "scale": 100}
_SLOT = {"profile_id": PROFILE.id, "profile_sha256": PROFILE.sha256}
_DEFAULT_EXPERT = {"ironing_flow": 10, "inner_wall_acceleration": 0}


@dataclass(frozen=True)
class Plate:
    user: User
    file: File
    printer_id: int

    def request(self, **choices):
        return {
            "model_id": self.file.model_id,
            "source_file_id": self.file.id,
            "engine_id": ENGINE.id,
            "profile_id": PROFILE.id,
            **choices,
        }


@pytest.fixture
def tool(api, e2e_db, monkeypatch):
    return mcp_caller(e2e_db, monkeypatch)


@pytest.fixture
def plate(e2e_db, superuser_headers, request):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    user = build_user(e2e_db, "bench-operator")
    collection = build_collection(e2e_db, "Prototypes")
    grant_collection_role(e2e_db, user, collection, CollectionRole.EDIT)
    model = build_model(e2e_db, "Clip", collection=collection)
    kind = getattr(request, "param", FileType.STL)
    if kind == FileType.STL:
        filename, mesh = "clip.stl", box_stl(10, 12, 14)
    else:
        fixture = (
            FIXTURES_DIR / "cascadio_material.stp"
            if kind == FileType.STEP
            else FIXTURES_DIR / "project-conversion" / "orca-2.5.3.3mf"
        )
        filename, mesh = fixture.name, fixture.read_bytes()
    backend = get_backend()
    key = backend.blob_key(model.slug, 1, filename)
    store_owned_bytes(e2e_db, backend, key, mesh, object_kind="artifact")
    file = build_file(
        e2e_db,
        model,
        filename=filename,
        file_type=kind,
        path=key,
        size_bytes=len(mesh),
        sha256=hashlib.sha256(mesh).hexdigest(),
    )
    printer_profile = build_printer_profile(
        e2e_db,
        printer_model=PROFILE.machine_model,
        expenses={
            "acquisition_cost": 500,
            "lifetime_hours": 1000,
            "lifetime_maintenance": 0,
            "power_watts": 100,
            "electricity_per_kwh": 0.20,
            "extra_per_hour": 0.1,
        },
    )
    printer = build_printer(
        e2e_db, model_name=PROFILE.machine_model, cost_profile_id=printer_profile.id
    )
    grant_printer_role(e2e_db, user, printer, PrinterRole.VIEW)
    build_printer_tool(e2e_db, printer)
    build_material_slot(e2e_db, printer, spool_id=17, spool_filament_id=20)
    build_filament_profile(
        e2e_db, material="PLA", spoolman_filament_id=20, cost_per_kg=30
    )
    e2e_db.commit()
    return Plate(user, file, stored_id(printer))


@pytest.fixture
def controls(plate, tmp_path, e2e_db):
    profile = json.loads(CONFIG.read_bytes())
    profile["capabilities"] = [
        "multicolor",
        "color_paint",
        "modifiers",
        "object_settings",
        "support_paint",
    ]
    first = profile["profiles"][0]
    first.update(multicolor=True, expert_defaults=_DEFAULT_EXPERT)
    first["defaults"]["expert"] = _DEFAULT_EXPERT
    config = tmp_path / "controls.json"
    config.write_text(json.dumps(profile))
    _overlay.update(slicing_config=str(config))
    detail = build_filament_profile(e2e_db, material="PLA", cost_per_kg=10)
    e2e_db.commit()
    return [
        {**_SLOT, "color": "#FFAA00"},
        {**_SLOT, "color": "#00C5D8", "supply": {"filament_profile_id": detail.id}},
    ]


async def _inspect_project(tool, plate):
    return await _ok(
        tool,
        "validate_slice_configuration",
        plate,
        model_id=plate.file.model_id,
        source_file_id=plate.file.id,
    )


def _reviewed(description, controls):
    manifest = description["manifest"]
    layouts = []
    for plate in manifest["plates"]:
        values = {**manifest["settings"], **plate["settings"]}
        expert = {
            key: values.get("expert", {}).get(key, value)
            for key, value in _DEFAULT_EXPERT.items()
        }
        layouts.append(
            {
                "number": plate["number"],
                "objects": plate["objects"],
                "settings": {
                    **PROFILE.defaults.model_dump(mode="json"),
                    **values,
                    "expert": expert,
                    "enable_support": True,
                },
            }
        )
    active = layouts.pop()
    return {
        "project": {**description["project"], "acknowledged": True},
        "plate_number": active["number"],
        "objects": active["objects"],
        "settings": active["settings"],
        "other_plates": layouts,
        "filaments": controls if manifest["filaments"] else [],
    }


async def _restricted(tool, name, plate, **arguments):
    reply = await tool(name, user=plate.user, scopes=_WRITE, **arguments)
    assert reply["isError"], reply
    assert "403" in reply["content"][0]["text"]
    assert "cost_per_kg" not in json.dumps(reply)


async def _ok(tool, name, plate, **arguments):
    result = await tool(name, user=plate.user, scopes=_WORKSHOP, **arguments)
    assert not result.get("isError"), result
    return result["structuredContent"]


async def _enqueue(tool, plate, **choices):
    validated = await _ok(
        tool, "validate_slice_configuration", plate, **plate.request(**choices)
    )
    return await _ok(tool, "slice_model", plate, submission=validated["submission"])


@pytest.mark.asyncio
class TestMcpSlicing:
    async def test_rejects_an_unpinned_browser_selection(
        self, tool, plate, tmp_path, monkeypatch, e2e_db
    ):
        browser_bundle(tmp_path, monkeypatch)
        request = plate.request(
            engine_id="browser", profile_id=PRESET.removesuffix(".json")
        )

        result = await tool(
            "validate_slice_configuration", user=plate.user, scopes=_WORKSHOP, **request
        )

        assert result["isError"]
        assert "editor_url" not in json.dumps(result)
        assert not e2e_db.exec(select(SliceRequest)).all()

    @pytest.mark.parametrize("remote", [False, True])
    async def test_keeps_browser_execution_in_the_interactive_editor(
        self, tool, plate, e2e_db, tmp_path, monkeypatch, remote
    ):
        browser_bundle(tmp_path, monkeypatch)
        if not remote:
            _overlay.update(slicing_runner="", slicing_config="")
        profile_id = PRESET.removesuffix(".json")
        engines = await _ok(tool, "list_slicing_engines", plate)
        browser = next(row for row in engines["engines"] if row["id"] == "browser")
        choices = plate.request(
            engine_id="browser",
            provider_sha256=browser["provider_sha256"],
            profile_id=profile_id,
            settings={"wall_loops": 4},
        )

        validation = await _ok(tool, "validate_slice_configuration", plate, **choices)

        assert validation["requires_browser_session"] is True
        assert validation["requires_project_review"] is False
        assert validation["engine"]["execution"] == "browser"
        assert validation["profile"]["id"] == profile_id
        assert validation["input"]["configuration"]["settings"]["wall_loops"] == 4
        assert validation["input"]["source_sha256"] == plate.file.sha256
        assert validation["editor_url"].endswith(
            f"/models/{plate.file.model_id}?slice=1&artifact={plate.file.id}"
            f"&sliceEngine=browser&sliceProfile={profile_id}"
        )
        assert "wall_loops" not in validation["editor_url"]
        assert [row["id"] for row in validation["remote_engines"]] == (
            [ENGINE.id] if remote else []
        )
        assert "browser" in validation["instructions"].lower()
        assert "submission" not in validation
        assert "validation_token" not in json.dumps(validation)
        assert not e2e_db.exec(select(SliceRequest)).all()
        assert not e2e_db.exec(select(PrintJob)).all()

    async def test_keeps_expired_estimates_out_of_approval(
        self, tool, plate, e2e_db, work_engine
    ):
        accepted = await _enqueue(tool, plate)
        work_engine.drain()
        request = e2e_db.get_one(SliceRequest, accepted["id"])
        request.expires_at = utcnow() - timedelta(seconds=1)
        e2e_db.commit()

        status = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        assert status["stage"] == "expired"
        assert status["result"]["grams"] == 10
        assert status.get("approval_url") is None

    @pytest.mark.parametrize("plate", [FileType.THREE_MF, FileType.STEP], indirect=True)
    async def test_reviews_a_project_before_submitting_it(
        self, tool, plate, controls, e2e_db, work_engine
    ):
        description = await _inspect_project(tool, plate)

        assert description["requires_project_review"] is True
        assert description["manifest"]["source_sha256"] == plate.file.sha256
        assert description["project"]["acknowledged"] is False
        assert description["project"]["format"] == plate.file.file_type.value
        assert description["warnings"] == description["manifest"]["warnings"]
        assert description["review_url"].endswith(f"?slice=1&artifact={plate.file.id}")
        assert "submission" not in description
        assert e2e_db.exec(select(SliceRequest)).first() is None

        layout = _reviewed(description, controls)
        accepted = await _enqueue(tool, plate, **layout)
        work_engine.drain()
        result = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        assert result["stage"] == "completed", result
        assert result["plan"]["project"] == layout["project"]
        assert result["plan"]["design_version_id"] == plate.file.design_version_id
        assert result["approval_url"] == result["preview_url"]
        assert set(description["warnings"]) <= set(result["warnings"])
        config = result["plan"]["configuration"]
        assert config["objects"] == layout["objects"]
        assert config["plate_number"] == layout["plate_number"]
        assert config["other_plates"] == layout["other_plates"]
        assert config["settings"] == layout["settings"]
        if plate.file.file_type == FileType.THREE_MF:
            assert config["filaments"] == controls
            assert config["plate_number"] == 2
            assert config["other_plates"][0]["objects"][0]["supports"]
            assert config["settings"]["expert"] == {
                "ironing_flow": 10,
                "inner_wall_acceleration": 10_000,
            }
        assert e2e_db.exec(select(PrintJob)).first() is None
        assert len(e2e_db.exec(select(SliceRequest)).all()) == 1

    @pytest.mark.parametrize("plate", [FileType.THREE_MF], indirect=True)
    async def test_refuses_implicit_project_conversions(
        self, tool, plate, controls, e2e_db
    ):
        description = await _inspect_project(tool, plate)
        original = _reviewed(description, controls)
        unconfirmed = await _ok(
            tool,
            "validate_slice_configuration",
            plate,
            **plate.request(project=description["project"]),
        )
        assert unconfirmed["requires_project_review"]
        assert "submission" not in unconfirmed
        for change in (
            {"project": {**original["project"], "manifest_sha256": "0" * 64}},
            {"plate_number": None},
            {"other_plates": []},
            {"other_plates": [{"number": 1, "objects": [_POSE]}]},
            {"objects": None},
            {"settings": {"wall_loops": 5}},
            {"filaments": []},
        ):
            result = await tool(
                "validate_slice_configuration",
                user=plate.user,
                scopes=_WORKSHOP,
                **plate.request(**(original | change)),
            )
            assert result["isError"], (change, result)
            assert "submission" not in result.get("structuredContent", {})

        assert e2e_db.exec(select(SliceRequest)).first() is None

    async def test_preserves_advanced_plate_edits(
        self, tool, plate, controls, work_engine
    ):
        obj = {
            **_POSE,
            "supports": [{"first": 0, "last": 2, "mode": "enforce"}],
            "colors": [{"first": 3, "last": 7, "filament": 2}],
            "overrides": {"sparse_infill_density": 25},
            "modifiers": [
                {
                    "kind": "modifier",
                    "width": 6,
                    "depth": 7,
                    "height": 2,
                    "x": 1,
                    "y": 2,
                    "z": 3,
                    "overrides": {"wall_loops": 4},
                },
            ],
        }
        edits = {"enable_support": True, "expert": {"ironing_flow": 18}}
        choices = plate.request(objects=[obj], settings=edits, filaments=controls)
        checked = await _ok(tool, "validate_slice_configuration", plate, **choices)
        assert checked["additional_materials"][0]["filament"]["cost_per_kg"] == 10
        assert checked["requires_project_review"] is False
        first = await _ok(tool, "slice_model", plate, submission=checked["submission"])
        second = await _enqueue(
            tool,
            plate,
            objects=[obj],
            settings={**edits, "wall_loops": 3},
            filaments=controls,
        )
        changed = await _enqueue(
            tool,
            plate,
            objects=[obj],
            settings=edits,
            filaments=[controls[0], {**controls[1], "color": "#771111"}],
        )
        work_engine.drain()
        detail = await _ok(tool, "get_slice_status", plate, slice_id=first["id"])

        assert detail["stage"] == "completed"
        assert detail["plan"]["configuration"]["objects"] == [obj]
        assert detail["plan"]["configuration"]["filaments"] == controls
        assert detail["plan"]["configuration"]["settings"]["expert"] == {
            **_DEFAULT_EXPERT,
            "ironing_flow": 18,
        }
        assert detail["result"]["filament_grams"] == [4, 6]
        comparison = await _ok(
            tool, "compare_slices", plate, left=first["id"], right=second["id"]
        )
        assert comparison["filament_grams_delta"] == [0, 5]
        alternate = await _ok(
            tool, "compare_slices", plate, left=first["id"], right=changed["id"]
        )
        assert alternate.get("filament_grams_delta") is None

    async def test_checks_secondary_inventory_for_every_tool(
        self, tool, plate, controls, work_engine, e2e_db
    ):
        options = plate.request(filaments=controls)
        await _restricted(tool, "validate_slice_configuration", plate, **options)
        checked = await _ok(tool, "validate_slice_configuration", plate, **options)
        submission = checked["submission"]
        await _restricted(tool, "slice_model", plate, submission=submission)
        assert e2e_db.exec(select(SliceRequest)).first() is None
        first = await _ok(tool, "slice_model", plate, submission=submission)
        await _restricted(tool, "cancel_slice", plate, slice_id=first["id"])
        second = await _enqueue(tool, plate, filaments=controls)
        work_engine.drain()

        await _restricted(tool, "get_slice_status", plate, slice_id=first["id"])
        await _restricted(
            tool, "compare_slices", plate, left=first["id"], right=second["id"]
        )
        assert e2e_db.exec(select(PrintJob)).first() is None

    async def test_rejects_a_project_on_the_stl_path(self, tool, plate, e2e_db):
        project = {
            "format": "3mf",
            "parts": ["a" * 64],
            "manifest_sha256": "c" * 64,
            "acknowledged": True,
        }
        response = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            **plate.request(project=project),
        )

        assert response["isError"]
        assert e2e_db.exec(select(SliceRequest)).first() is None

    async def test_refuses_extras_from_another_session(self, tool, plate, e2e_db):
        other = build_user(e2e_db, "other-operator")
        e2e_db.commit()
        foreign = staging.stage(other, "other.stl", io.BytesIO(box_stl(4, 6, 8)))
        response = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            **plate.request(
                extras=[foreign.model_dump(mode="json")],
                objects=[_POSE, {**_POSE, "source": 1, "x": 24}],
            ),
        )

        assert response["isError"]
        assert "slicing_invalid_source" in response["content"][0]["text"]
        assert e2e_db.exec(select(SliceRequest)).first() is None

    async def test_keeps_owned_stl_copies_export_only(
        self, tool, plate, e2e_db, work_engine
    ):
        extra = staging.stage(plate.user, "own.stl", io.BytesIO(box_stl(5, 6, 7)))
        objects = [_POSE, {**_POSE, "source": 1, "x": 24}]
        accepted = await _enqueue(
            tool, plate, extras=[extra.model_dump(mode="json")], objects=objects
        )
        work_engine.drain()
        result = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        assert result["stage"] == "completed", result
        assert result["plan"]["configuration"]["objects"] == objects
        assert result["plan"]["extras"] == [extra.model_dump(mode="json")]
        assert result["revision_file_id"] is None
        assert e2e_db.exec(select(PrintJob)).first() is None

    async def test_requires_an_explicit_profile_for_stl(self, tool, plate):
        response = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            model_id=plate.file.model_id,
            source_file_id=plate.file.id,
        )
        assert response["isError"]
        assert "profile" in response["content"][0]["text"]

    async def test_selects_the_requested_desktop_provider(
        self, tool, plate, work_engine, tmp_path
    ):
        registry = tmp_path / "providers.json"
        providers = [
            {
                "id": key,
                "label": key,
                "execution": mode,
                "runner": str(RUNNER),
                "config": str(CONFIG),
                "enabled": True,
            }
            for key, mode in (("boxed", "container"), ("desk", "desktop"))
        ]
        registry.write_text(json.dumps({"providers": providers}))
        _overlay.update(
            slicing_runner="", slicing_config="", slicing_providers=str(registry)
        )

        available = await _ok(tool, "list_slicing_engines", plate)
        assert {item["id"] for item in available["engines"]} == {"desk", "boxed"}
        desk = next(row for row in available["engines"] if row["id"] == "desk")
        accepted = await _enqueue(
            tool, plate, engine_id="desk", provider_sha256=desk["provider_sha256"]
        )
        work_engine.drain()
        status = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        assert status["stage"] == "completed"
        assert status["plan"]["engine"]["id"] == "desk"
        assert status["plan"]["engine"]["execution"] == "desktop"
        assert status["plan"]["engine"]["provider_sha256"] == desk["provider_sha256"]
        assert (
            status["plan"]["configuration"]["provider_sha256"]
            == desk["provider_sha256"]
        )

    async def test_presents_a_native_preview_for_operator_review(
        self, tool, plate, work_engine, e2e_db
    ):
        engines = await _ok(tool, "list_slicing_engines", plate)
        catalog = await _ok(
            tool, "list_slicing_profiles", plate, engine_id=engines["engines"][0]["id"]
        )
        target = catalog["printers"][0]
        feed = target["feeds"][0]
        assert feed["material"] == "PLA"

        accepted = await _enqueue(
            tool,
            plate,
            printer_id=target["id"],
            feed_id=feed["id"],
            spool_id=feed["spool_id"],
            settings={"wall_loops": 3},
        )
        assert accepted["stage"] == "queued"
        work_engine.drain()
        result = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        assert result["stage"] == "completed", result
        assert result["result"]["seconds"] == 1800
        assert result["result"]["grams"] == 15
        assert result["result"]["cost"]["total"] == 0.76
        assert result["plan"]["source_sha256"] == plate.file.sha256
        assert result["plan"]["design_version_id"] == plate.file.design_version_id
        assert result["plan"]["target"]["feed"]["spool_id"] == 17
        assert (
            result["preview_url"]
            == f"https://vault.example.test/models/{plate.file.model_id}?slice=1&artifact={plate.file.id}&sliceId={accepted['id']}"
        )
        assert result["requires_operator_approval"] is True
        assert result["approval_url"] == result["preview_url"]
        assert (
            e2e_db.exec(select(File).where(File.file_type == FileType.GCODE)).first()
            is None
        )
        assert e2e_db.exec(select(PrintJob)).first() is None

    async def test_slices_only_the_requested_plate_in_a_multi_plate_workspace(
        self, tool, plate, work_engine, e2e_db
    ):
        other = {
            "number": 1,
            "settings": PROFILE.defaults.model_dump(mode="json"),
            "objects": [
                {"source": 0, "x": 40, "y": 2, "rx": 0, "ry": 0, "rz": 90, "scale": 80}
            ],
        }
        accepted = await _enqueue(
            tool,
            plate,
            plate_number=2,
            other_plates=[other],
            settings={"wall_loops": 4},
        )
        work_engine.drain()
        result = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])

        configuration = result["plan"]["configuration"]
        assert configuration["plate_number"] == 2
        assert configuration["settings"]["wall_loops"] == 4
        assert configuration["other_plates"] == [other]
        assert result["stage"] == "completed"
        assert result["requires_operator_approval"] is True
        assert len(e2e_db.exec(select(SliceRequest)).all()) == 1
        assert e2e_db.exec(select(PrintJob)).first() is None

    async def test_restricts_slices_to_upload_grants(self, tool, plate, e2e_db):
        checked = await _ok(
            tool, "validate_slice_configuration", plate, **plate.request()
        )
        result = await tool(
            "slice_model",
            user=plate.user,
            scopes=_READ,
            submission=checked["submission"],
        )
        assert result["isError"]
        assert "403" in result["content"][0]["text"]
        assert e2e_db.exec(select(SliceRequest)).first() is None

    async def test_keeps_inventory_private_without_printer_read(self, tool, plate):
        catalog = await tool(
            "list_slicing_profiles", user=plate.user, scopes=_WRITE, engine_id=ENGINE.id
        )
        assert catalog["structuredContent"]["printers"] == []
        assert catalog["structuredContent"]["filaments"] == []
        result = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WRITE,
            **plate.request(printer_id=plate.printer_id),
        )
        assert result["isError"]
        assert "403" in result["content"][0]["text"]

    async def test_refuses_a_substituted_spool(self, tool, plate, e2e_db):
        result = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            **plate.request(
                printer_id=plate.printer_id, feed_id="manual:slot0", spool_id=19
            ),
        )
        assert result["isError"]
        assert "409" in result["content"][0]["text"]
        assert e2e_db.exec(select(SliceRequest)).first() is None

    async def test_cancels_an_assistant_slice(self, tool, plate, work_engine):
        accepted = await _enqueue(tool, plate)
        response = await _ok(tool, "cancel_slice", plate, slice_id=accepted["id"])
        assert response["stage"] == "cancelled"
        work_engine.drain()
        finished = await _ok(tool, "get_slice_status", plate, slice_id=accepted["id"])
        assert finished["result"] is None
        assert finished.get("approval_url") is None

    async def test_compares_an_assistants_previews(self, tool, plate, work_engine):
        first = await _enqueue(tool, plate)
        second = await _enqueue(tool, plate, settings={"wall_loops": 3})
        work_engine.drain()
        comparison = await _ok(
            tool, "compare_slices", plate, left=first["id"], right=second["id"]
        )
        assert comparison["changed_settings"] == ["wall_loops"]
        assert not comparison["artifact_changed"]
        assert comparison["placement_pairs"] == []
        assert (comparison["seconds_delta"], comparison["grams_delta"]) == (600, 5)
        assert comparison["right"]["preview_url"].endswith(second["id"])

    @pytest.mark.parametrize(
        "overrides",
        [
            {"post_process": "untrusted"},
            {"expert": {"ironing_flow": 101}},
            {"expert": {"post_process": "untrusted"}},
        ],
    )
    async def test_rejects_unapproved_overrides(self, tool, plate, e2e_db, overrides):
        result = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            **plate.request(settings=overrides),
        )
        assert result["isError"]
        assert e2e_db.exec(select(SliceRequest)).first() is None
