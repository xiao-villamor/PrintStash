"""A person sends a print to a Bambu printer and follows it to its end.

The emulated printer reports the job as published recordings show it: the old
job first, then the new one. Nothing here was tried on a printer.
"""

import asyncio

import pytest
import pytest_asyncio
from printstash_core.printers.bambu import BambuClient

from app.db.models import FileType, PrinterProvider, PrinterStatus
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.factories.stock_reservations import build_sliced_demand
from tests.fakes.bambu_run import BambuRun, Reporting, SentJob
from tests.fakes.mock_bambu import FakeFtpTls, make_mqtt_factory
from tests.fakes.print_sim import PrintSim
from tests.fixtures.three_mf_projects import build_sliced_project

PREVIOUS = SentJob("bracket", "1501", layers=60)


class Workshop:
    """One printer, its queue and the history a person reads."""

    def __init__(self, api, headers, printer, run, wires, registry):
        self._api, self._headers = api, headers
        self._printer, self._registry = printer, registry
        self.run, self.wires = run, wires

    async def print(self, project):
        queued = await self._api.post(
            "/api/v1/fleet/queue",
            json={
                "file_id": project.id,
                "plate_index": 1,
                "printer_id": self._printer.id,
            },
            headers=self._headers,
        )
        assert await dispatch_next(self._registry) == queued.json()["id"]
        return queued.json()["id"]

    async def reconnected(self):
        async with asyncio.timeout(10):
            while not any(wire.listening for wire in self.wires):
                await asyncio.sleep(0.01)

    async def states(self):
        history = await self._api.get(
            f"/api/v1/printers/{self._printer.id}/jobs", headers=self._headers
        )
        return {
            row["id"]: row["state"]
            for row in history.json()
            if row["external_subtask_id"] != PREVIOUS.run_id
        }

    async def shows(self, expected):
        states = None
        try:
            async with asyncio.timeout(10):
                while (states := await self.states()) != expected:
                    await asyncio.sleep(0.01)
        except TimeoutError:
            pytest.fail(f"expected {expected}, last saw {states}")


@pytest_asyncio.fixture(params=list(Reporting))
async def workshop(request, api, superuser_headers, e2e_db, monkeypatch):
    from app.main import app

    run = BambuRun(request.param, PREVIOUS)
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
    hub, registry = app.state.printer_hub, app.state.printer_provider_registry
    hub._provider_builder = registry
    await hub.add_printer(printer.id)
    async with asyncio.timeout(10):
        while not run.listeners:
            await asyncio.sleep(0.01)
    yield Workshop(api, superuser_headers, printer, run, wires, registry)
    await hub.stop_all()


@pytest.fixture
def cube(e2e_db):
    project = build_file(
        e2e_db,
        build_model(e2e_db, "Cube"),
        filename="cube.gcode.3mf",
        file_type=FileType.GCODE,
    )
    get_backend().write_bytes(build_sliced_project(), project.path)
    build_sliced_demand(e2e_db, project, 1, {0: 12})
    return project


class TestBambuPrint:
    @pytest.mark.asyncio
    async def test_follows_a_sent_print_from_the_old_job_to_its_own_end(
        self, workshop, cube
    ):
        job = await workshop.print(cube)
        workshop.run.full()
        await workshop.shows({job: "started"})

        workshop.run.prepare()
        await workshop.shows({job: "printing"})
        workshop.run.run()
        workshop.run.pause()
        await workshop.shows({job: "paused"})
        workshop.run.resume()
        workshop.run.print_layers(80)
        await workshop.shows({job: "printing"})
        workshop.run.finish()

        await workshop.shows({job: "completed"})

    @pytest.mark.asyncio
    async def test_a_connection_lost_before_the_print_begins_does_not_complete_it(
        self, workshop, cube
    ):
        job = await workshop.print(cube)
        workshop.run.name_next_job(workshop.run.sent)
        [live] = [wire for wire in workshop.wires if wire.listening]
        live.drop()
        await workshop.reconnected()
        workshop.run.full()

        workshop.run.prepare()
        await workshop.shows({job: "printing"})
        workshop.run.run()
        workshop.run.finish()

        await workshop.shows({job: "completed"})

    @pytest.mark.asyncio
    async def test_a_print_resumed_after_a_power_cut_stays_one_job(
        self, workshop, cube
    ):
        job = await workshop.print(cube)
        workshop.run.prepare()
        await workshop.shows({job: "printing"})
        workshop.run.run()
        workshop.run.print_layers(50)
        workshop.run.pause()
        await workshop.shows({job: "paused"})

        [live] = [wire for wire in workshop.wires if wire.listening]
        live.drop()
        workshop.run.power_cycle()
        await workshop.shows({job: "failed"})
        await workshop.reconnected()
        workshop.run.go_on_after_power_cut(20)
        await workshop.shows({job: "printing"})
        workshop.run.finish()

        await workshop.shows({job: "completed"})

    @pytest.mark.asyncio
    async def test_a_start_given_up_at_rest_is_shown_as_failed(self, workshop, cube):
        job = await workshop.print(cube)
        workshop.run.refuse_at_rest()

        await workshop.shows({job: "failed"})

    @pytest.mark.asyncio
    async def test_a_print_that_ends_while_the_connection_is_lost_is_completed(
        self, workshop, cube
    ):
        job = await workshop.print(cube)
        workshop.run.prepare()
        workshop.run.run()
        await workshop.shows({job: "printing"})

        [live] = [wire for wire in workshop.wires if wire.listening]
        live.drop()
        workshop.run.finish()

        await workshop.shows({job: "completed"})
