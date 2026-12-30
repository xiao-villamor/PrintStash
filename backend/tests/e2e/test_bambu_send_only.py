"""A person sends a file to a Bambu printer and starts it on its screen.

Without Developer Mode the printer takes files and no commands. PrintStash puts
the file on its memory card, says nothing started and holds nothing for it. When
somebody picks that file on the screen, the print is recorded as one started at
the printer, of the revision that was sent.

The emulated printer reports the start as published recordings show it. Nothing
here was tried on a printer.
"""

import asyncio
from pathlib import PurePosixPath

import pytest
import pytest_asyncio
from printstash_core.printers.bambu import BambuClient

from app.db.models import FileType, PrinterProvider, PrinterStatus
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.fakes.bambu_run import BambuRun, Reporting, SentJob
from tests.fakes.mock_bambu import FakeFtpTls, make_mqtt_factory
from tests.fakes.print_sim import PrintSim
from tests.fixtures.three_mf_projects import build_sliced_project

PREVIOUS = SentJob("bracket", "1501", layers=60)
SIGNED_COMMANDS_ONLY = "20000000"
NAME = "My big cube.gcode.3mf"


class Bench:
    """A printer without Developer Mode, its card and what a person reads."""

    def __init__(self, api, headers, printer, run, card, wires):
        self._api, self._headers = api, headers
        self.route = f"/api/v1/printers/{printer.id}"
        self.run, self.card, self.wires = run, card, wires

    async def read(self, path):
        answer = await self._api.get(path, headers=self._headers)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def send(self, project, plate):
        return await self._api.post(
            f"{self.route}/send",
            json={"file_id": project.id, "plate_index": plate},
            headers=self._headers,
        )

    @property
    def stored(self):
        return [PurePosixPath(path).name for path in self.card.files]

    def commands(self):
        return [
            body for wire in self.wires for body in wire.published if "print" in body
        ]

    async def prints(self):
        """Every job but the one the printer already showed."""
        return [
            job
            for job in await self.read(f"{self.route}/jobs")
            if job["external_subtask_id"] != PREVIOUS.run_id
        ]

    async def prints_are(self, expected):
        seen = None
        try:
            async with asyncio.timeout(10):
                while (
                    seen := sorted(
                        (job["source"], job["state"]) for job in await self.prints()
                    )
                ) != sorted(expected):
                    await asyncio.sleep(0.01)
        except TimeoutError:
            pytest.fail(f"expected {expected}, last saw {seen}")


@pytest_asyncio.fixture(params=list(Reporting))
async def bench(request, api, superuser_headers, e2e_db, monkeypatch):
    from app.main import app

    run = BambuRun(request.param, PREVIOUS, functions=SIGNED_COMMANDS_ONLY)
    factory, wires = make_mqtt_factory(
        PrintSim(total_mm=1, total_seconds=1, print_seconds=1), run=run
    )
    card = FakeFtpTls()
    monkeypatch.setattr(BambuClient, "_default_mqtt_client", staticmethod(factory))
    monkeypatch.setattr(BambuClient, "_ftps_client", lambda _client: card)
    printer = build_printer(
        e2e_db,
        provider=PrinterProvider.BAMBU_LAN,
        status=PrinterStatus.READY,
        bambu_host="127.0.0.1",
        bambu_serial="01P00A000000001",
        bambu_access_code="31415926",
    )
    hub = app.state.printer_hub
    hub._provider_builder = app.state.printer_provider_registry
    await hub.add_printer(printer.id)
    async with asyncio.timeout(10):
        while not run.listeners:
            await asyncio.sleep(0.01)
    yield Bench(api, superuser_headers, printer, run, card, wires)
    await hub.stop_all()


@pytest.fixture
def cube(e2e_db):
    project = build_file(
        e2e_db,
        build_model(e2e_db, "Cube"),
        filename=NAME,
        file_type=FileType.GCODE,
    )
    get_backend().write_bytes(build_sliced_project(), project.path)
    return project


class TestStartOnTheScreen:
    @pytest.mark.asyncio
    async def test_records_the_print_of_the_sent_file(self, bench, cube):
        sent = await bench.send(cube, 2)

        assert sent.status_code == 200, sent.text
        [on_card] = bench.stored
        assert on_card.startswith("My-big-cube.gcode-plate-2__vault-")
        assert bench.commands() == []
        await bench.prints_are([("vault", "completed")])
        [upload] = await bench.prints()
        assert upload["started_at"] is None
        [history] = await bench.read(f"/api/v1/models/{cube.model_id}/print-jobs")
        assert history["only_sent"] is True
        assert upload["operator_gate_state"] == "not_required"
        assert {job["state"] for job in await bench.read("/api/v1/fleet/queue")} == {
            "completed"
        }
        assert (await bench.read(bench.route))["status"] == "ready"

        bench.run.start_from_card(on_card, plate=2)
        bench.run.run()
        await bench.prints_are([("vault", "completed"), ("external", "printing")])
        bench.run.print_layers(50)
        bench.run.finish()

        await bench.prints_are([("vault", "completed"), ("external", "completed")])
        [printed] = [job for job in await bench.prints() if job["source"] == "external"]
        assert (printed["file_id"], printed["display_name"]) == (cube.id, NAME)
        history = await bench.read(f"/api/v1/models/{cube.model_id}/print-jobs")
        assert {(job["source"], job["only_sent"]) for job in history} == {
            ("vault", True),
            ("external", False),
        }
        models = await bench.read("/api/v1/models")
        assert [model["name"] for model in models] == ["Cube"]
