"""An assistant may prepare a private slice. Only an operator may publish it."""

import hashlib
from dataclasses import dataclass

import pytest
from sqlmodel import select

from app.core.config import _overlay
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
from tests.factories.storage import store_owned_bytes

_READ = ("read",)
_WRITE = (*_READ, "upload")
_WORKSHOP = (*_WRITE, "printers:read")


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
def plate(e2e_db, superuser_headers):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    user = build_user(e2e_db, "bench-operator")
    collection = build_collection(e2e_db, "Prototypes")
    grant_collection_role(e2e_db, user, collection, CollectionRole.EDIT)
    model = build_model(e2e_db, "Clip", collection=collection)
    mesh = box_stl(10, 12, 14)
    backend = get_backend()
    key = backend.blob_key(model.slug, 1, "clip.stl")
    store_owned_bytes(e2e_db, backend, key, mesh, object_kind="artifact")
    file = build_file(
        e2e_db,
        model,
        filename="clip.stl",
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

    async def test_compares_an_assistants_previews(self, tool, plate, work_engine):
        first = await _enqueue(tool, plate)
        second = await _enqueue(tool, plate, settings={"wall_loops": 3})
        work_engine.drain()
        comparison = await _ok(
            tool, "compare_slices", plate, left=first["id"], right=second["id"]
        )
        assert comparison["changed_settings"] == ["wall_loops"]
        assert (comparison["seconds_delta"], comparison["grams_delta"]) == (600, 5)
        assert comparison["right"]["preview_url"].endswith(second["id"])

    async def test_rejects_unapproved_overrides(self, tool, plate, e2e_db):
        result = await tool(
            "validate_slice_configuration",
            user=plate.user,
            scopes=_WORKSHOP,
            **plate.request(settings={"post_process": "untrusted"}),
        )
        assert result["isError"]
        assert e2e_db.exec(select(SliceRequest)).first() is None
