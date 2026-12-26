"""Completed prints contribute only the slicer estimate for the printed file or plate."""

import io
import zipfile
from pathlib import Path

import pytest

from app.db.models import FileType, PrinterProvider
from app.modules.derivatives.producers import derive_gcode
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    BambuLanProvider,
    build_provider_registry,
    get_provider_client,
    status_from_reply,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.fakes.mock_bambu import FakeFtpTls, make_mqtt_factory
from tests.fakes.mock_prusalink import create_app
from tests.fakes.print_sim import PrintSim
from tests.fakes.server import start_server
from tests.paths import FIXTURES_DIR, require_fixtures

BAMBU_SLICE = FIXTURES_DIR / "bambu_studio_sample.gcode"
PRUSA_SLICE = FIXTURES_DIR / "real_prusa_mk4_spatula.gcode"
require_fixtures(BAMBU_SLICE, PRUSA_SLICE)


@pytest.fixture
def prusalink(e2e_db):
    metadata: dict[str, object] = {"filament used [g]": 12.5}
    emulator, sim = create_app(
        api_key="test-key", file_metadata=metadata, print_seconds=600
    )
    running = start_server(emulator)
    try:
        printer = build_printer(
            e2e_db,
            provider=PrinterProvider.PRUSALINK,
            prusalink_url=running.base_url,
            prusalink_auth_mode="api_key",
            prusalink_api_key="test-key",
        )
        client = get_provider_client(printer, registry=build_provider_registry())
        yield printer.id, client, sim, metadata
    finally:
        running.stop()


async def _poll(hub, printer_id, provider):
    status = status_from_reply(await provider.query_status())
    assert status is not None
    await hub._handle_status(
        printer_id, status, client=provider, provider=provider.provider
    )


async def _print_stats(api, headers):
    response = await api.get("/api/v1/models/stats/prints", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


class TestPrinterFilamentStatistics:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("plate", "grams", "cost"),
        [
            pytest.param(1, 18.25, 0.52, id="bambu-studio"),
            pytest.param(2, 20, None, id="weight-only"),
        ],
    )
    async def test_counts_only_the_selected_bambu_plate(
        self, api, superuser_headers, e2e_db, monkeypatch, plate, grams, cost
    ):
        serial = "01P00A000000000"
        printer = build_printer(
            e2e_db, provider=PrinterProvider.BAMBU_LAN, bambu_serial=serial
        )
        artifact = build_file(
            e2e_db,
            build_model(e2e_db),
            filename="pair.gcode.3mf",
            file_type=FileType.GCODE,
        )
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.write(BAMBU_SLICE, "Metadata/plate_1.gcode")
            archive.writestr(
                "Metadata/plate_2.gcode", "; total filament weight [g] : 20\nG28\n"
            )
        get_backend().write_bytes(package.getvalue(), artifact.path)
        derive_gcode(artifact.id)
        report = {
            "print": {
                "command": "push_status",
                "msg": 0,
                "gcode_state": "IDLE",
                "ams": {"ams": []},
            }
        }
        factory, wires = make_mqtt_factory(
            PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
            pushall_report=report,
        )
        provider = BambuLanProvider(
            host="127.0.0.1",
            serial=serial,
            access_code="12345678",
            mqtt_client_factory=factory,
        )
        ftp = FakeFtpTls()
        monkeypatch.setattr(provider, "_ftps_client", lambda: ftp)
        hub = PrinterHub()
        printer_id, file_id = printer.id, artifact.id
        e2e_db.close()

        queued = await api.post(
            "/api/v1/fleet/queue",
            json={"file_id": file_id, "plate_index": plate, "printer_id": printer_id},
            headers=superuser_headers,
        )
        assert queued.status_code == 201, queued.text
        assert await dispatch_next(lambda _: provider) == queued.json()["id"]
        (start,) = [
            body["print"]
            for wire in wires
            for body in wire.published
            if "print" in body
        ]
        assert start["param"] == f"Metadata/plate_{plate}.gcode"
        (uploaded,) = ftp.files
        assert ftp.files[uploaded] == package.getvalue()
        for state in ("RUNNING", "FINISH", "FINISH"):
            report["print"].update(
                gcode_state=state,
                gcode_file=Path(uploaded).name,
                subtask_id=start["subtask_id"],
            )
            await _poll(hub, printer_id, provider)

        body = await _print_stats(api, superuser_headers)
        assert body["total_prints"] == 1
        assert body["total_filament_g"] == grams
        assert body["total_cost"] == cost
        assert body["data_coverage"]["slicer_filament"] == 1
        assert body["data_coverage"]["recorded_filament"] == 0

    @pytest.mark.asyncio
    async def test_counts_prusalink_file_estimates(
        self, api, superuser_headers, e2e_db, prusalink
    ):
        printer_id, client, sim, metadata = prusalink
        hub = PrinterHub()
        e2e_db.close()

        await client.start("demo.gcode")
        await _poll(hub, printer_id, client)
        active = await _print_stats(api, superuser_headers)
        assert active["total_prints"] == 0
        assert active["total_filament_g"] is None

        metadata.clear()
        sim.speed = float("inf")
        await _poll(hub, printer_id, client)

        body = await _print_stats(api, superuser_headers)
        assert body["total_prints"] == 1
        assert body["total_filament_g"] == 12.5
        assert body["data_coverage"]["slicer_filament"] == 1
        assert body["data_coverage"]["recorded_filament"] == 0

    @pytest.mark.asyncio
    async def test_uses_the_queued_prusa_slice(
        self, api, superuser_headers, e2e_db, prusalink
    ):
        printer_id, client, sim, _ = prusalink
        artifact = build_file(
            e2e_db,
            build_model(e2e_db),
            filename=PRUSA_SLICE.name,
            file_type=FileType.GCODE,
        )
        get_backend().write_bytes(PRUSA_SLICE.read_bytes(), artifact.path)
        derive_gcode(artifact.id)
        file_id = artifact.id
        e2e_db.close()
        hub = PrinterHub()

        queued = await api.post(
            "/api/v1/fleet/queue",
            json={"file_id": file_id, "printer_id": printer_id},
            headers=superuser_headers,
        )
        assert queued.status_code == 201, queued.text
        assert await dispatch_next(lambda _: client) == queued.json()["id"]
        assert sim.is_active()
        await _poll(hub, printer_id, client)
        sim.speed = float("inf")
        await _poll(hub, printer_id, client)

        body = await _print_stats(api, superuser_headers)
        assert body["total_prints"] == 1
        assert body["total_filament_g"] == 10.55
        assert body["total_cost"] == 0.38
        assert body["data_coverage"]["slicer_filament"] == 1
        assert body["data_coverage"]["recorded_filament"] == 0
