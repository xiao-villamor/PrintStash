"""Completed prints contribute only the slicer estimate for the printed file or plate."""

import io
import zipfile

import pytest

from app.db.models import FileType, PrinterProvider, PrintJobState
from app.modules.derivatives.producers import derive_gcode
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.prusalink import PrusaLinkClient
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_print_job, build_printer
from tests.fakes.mock_prusalink import create_app
from tests.fakes.server import start_server


class TestPrinterFilamentStatistics:
    @pytest.mark.asyncio
    async def test_counts_only_the_selected_bambu_plate(
        self, api, superuser_headers, e2e_db
    ):
        printer = build_printer(e2e_db, provider=PrinterProvider.BAMBU_LAN)
        artifact = build_file(
            e2e_db,
            build_model(e2e_db),
            filename="pair.gcode.3mf",
            file_type=FileType.GCODE,
        )
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(
                "Metadata/plate_1.gcode", "; total filament weight [g] : 80\nG28\n"
            )
            archive.writestr(
                "Metadata/plate_2.gcode", "; total filament weight [g] : 20\nG28\n"
            )
        get_backend().write_bytes(package.getvalue(), artifact.path)
        derive_gcode(artifact.id)
        job = build_print_job(
            e2e_db,
            artifact,
            printer=printer,
            plate_index=2,
            state=PrintJobState.STARTED,
        )
        hub = PrinterHub()
        report = {"filename": job.remote_filename, "state": "complete"}
        printer_id = printer.id
        e2e_db.close()

        await hub._handle_status(
            printer_id, {"print_stats": report}, provider=PrinterProvider.BAMBU_LAN
        )
        response = await api.get(
            "/api/v1/models/stats/prints", headers=superuser_headers
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total_filament_g"] == 20
        assert body["data_coverage"]["slicer_filament"] == 1
        assert body["data_coverage"]["recorded_filament"] == 0

    @pytest.mark.asyncio
    async def test_counts_prusalink_file_estimates(
        self, api, superuser_headers, e2e_db
    ):
        emulator, sim = create_app(
            api_key="test-key", file_metadata={"filament used [g]": 12.5}
        )
        running = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.PRUSALINK,
                prusalink_url=running.base_url,
            )
            client = PrusaLinkClient(
                running.base_url, auth_mode="api_key", api_key="test-key"
            )
            sim.start("demo.gcode")
            sim.state = "complete"
            hub = PrinterHub()
            printer_id = printer.id
            e2e_db.close()

            status = (await client.query_status())["result"]["status"]
            await hub._handle_status(
                printer_id, status, provider=PrinterProvider.PRUSALINK
            )
            response = await api.get(
                "/api/v1/models/stats/prints", headers=superuser_headers
            )
        finally:
            running.stop()

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total_filament_g"] == 12.5
        assert body["data_coverage"]["slicer_filament"] == 1
        assert body["data_coverage"]["recorded_filament"] == 0
