"""A print started on a Bambu's screen belongs to the revision that was sent.

PrintStash puts a file on the memory card and somebody starts it at the printer.
The name on the card carries the revision and its digest, and only both together
prove which file is printing. Guessing would charge a print to another revision,
so an unproven name leaves the file unknown, as before.
"""

import asyncio

import pytest
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.models import BambuConfig, ProviderError
from sqlmodel import col, func, select

from app.db.models import (
    SENTINEL_FILE_HASH,
    File,
    FileType,
    Model,
    PrinterProvider,
    PrintJob,
)
from app.modules.library import trash
from app.modules.printing import printer_hub
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import build_file, build_model, build_printer
from tests.factories.printable import SlicedPlate, build_printable_plates
from tests.fakes.bambu_run import BambuRun, Reporting, SentJob

OLD = SentJob("bracket", "1501", layers=60)
SHA = "a1b2c3d4e5f6" + "0" * 52
FAMILIES = pytest.mark.parametrize("reporting", list(Reporting))


class PrinterWithoutTheFile(BambuClient):
    """Reads reports as usual and remembers which files were asked for."""

    def __init__(self):
        super().__init__(BambuConfig("192.0.2.1", "01P00A000000001", "x"))
        self.asked_for = []

    async def download_artifact(self, remote_path, destination, *, max_bytes):
        self.asked_for.append(remote_path)
        raise ProviderError("missing", code="bambu_ftps_not_found")


class Watched:
    """One printer, what it says and the print PrintStash records of it."""

    def __init__(self, session):
        self._session = session
        self._hub = PrinterHub()
        self._read = 0
        self.client = PrinterWithoutTheFile()
        self.printer = build_printer(session, provider=PrinterProvider.BAMBU_LAN)

    async def follow(self, run, *, since=None):
        """Read the reports from *since*, or those not read yet."""
        for body in run.reports[self._read if since is None else since :]:
            await self._hub._handle_status(
                self.printer.id,
                self.client._normalize_status(body, hold_failure=True),
                client=self.client,
                provider=PrinterProvider.BAMBU_LAN,
            )
            await asyncio.gather(*self._hub._capture_tasks.values())
        self._read = len(run.reports)
        self._session.expire_all()
        newest = select(PrintJob).order_by(col(PrintJob.id).desc()).limit(1)
        return self._session.exec(newest).one()

    def models(self):
        return self._session.exec(select(func.count(col(Model.id)))).one()


@pytest.fixture
def watched(db_session, monkeypatch):
    monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
    return Watched(db_session)


@pytest.fixture
def project(db_session):
    """Two sliced plates of different weight."""
    return build_printable_plates(
        db_session,
        build_model(db_session, "Cube"),
        {1: SlicedPlate(grams=20.0), 2: SlicedPlate(grams=50.0)},
        filename="My cube.gcode.3mf",
        sha256=SHA,
    )


def delivered(file, *, digest=SHA[:12], ending=".3mf"):
    return f"My-cube.gcode-plate-1__vault-f{file.id}-{digest}{ending}"


@pytest.mark.usefixtures("threaded_hub_db")
class TestScreenStart:
    @FAMILIES
    @pytest.mark.asyncio
    async def test_records_the_revision_without_reading_the_card(
        self, watched, project, reporting
    ):
        run = BambuRun(reporting, OLD)
        await watched.follow(run)
        models = watched.models()
        watched.client.asked_for.clear()
        run.start_from_card(delivered(project))
        run.run()

        job = await watched.follow(run)

        assert (job.source, job.file_id, job.model_id, job.artifact_evidence) == (
            "external",
            project.id,
            project.model_id,
            "project_archived",
        )
        assert watched.client.asked_for == []
        assert watched.models() == models

    @pytest.mark.asyncio
    async def test_costs_the_plate_chosen_on_the_screen(self, watched, project):
        run = BambuRun(Reporting.EVERYTHING, OLD)
        run.start_from_card(delivered(project), plate=2)
        run.run()
        run.print_layers(50)
        run.finish()

        job = await watched.follow(run)

        assert (job.external_plate_index, job.filament_g_effective) == (2, 50.0)

    @pytest.mark.asyncio
    async def test_claims_no_plate_the_printer_does_not_name(self, watched, project):
        run = BambuRun(Reporting.CHANGES, OLD)
        run.start_from_card(delivered(project), plate=2)
        run.run()
        run.finish()

        job = await watched.follow(run)

        assert (job.file_id, job.plate_index, job.external_plate_index) == (
            project.id,
            None,
            None,
        )
        assert job.filament_g_effective is None

    @pytest.mark.asyncio
    async def test_knows_a_titled_project_by_its_address(self, watched, project):
        run = BambuRun(Reporting.EVERYTHING, OLD)
        run.start_from_card(delivered(project), title="A box for screws")
        run.run()

        assert (await watched.follow(run)).file_id == project.id

    @pytest.mark.asyncio
    async def test_knows_a_print_first_seen_under_way_by_its_name(
        self, watched, project
    ):
        run = BambuRun(Reporting.EVERYTHING, OLD)
        run.start_from_card(delivered(project))
        run.run()
        connected = len(run.reports)
        run.full()

        assert (await watched.follow(run, since=connected)).file_id == project.id

    @FAMILIES
    @pytest.mark.asyncio
    async def test_records_plain_gcode(self, watched, db_session, reporting):
        gcode = build_file(
            db_session,
            build_model(db_session, "Clip"),
            file_type=FileType.GCODE,
            filename="clip.gcode",
            sha256=SHA,
        )
        run = BambuRun(reporting, OLD)
        name = f"clip__vault-f{gcode.id}-{SHA[:12]}.gcode"
        run.change(gcode_state="PREPARE", gcode_file=name, subtask_name=name)
        run.run()

        job = await watched.follow(run)

        assert (job.file_id, job.artifact_evidence) == (gcode.id, "gcode_archived")

    @FAMILIES
    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("My-cube.gcode.3mf", id="renamed"),
            pytest.param("x__vault-f{id}-ffffffffffff.3mf", id="another-digest"),
            pytest.param("x__vault-f999999-a1b2c3d4e5f6.3mf", id="another-id"),
        ],
    )
    @pytest.mark.asyncio
    async def test_leaves_an_unproven_file_unknown(
        self, watched, db_session, project, reporting, name
    ):
        run = BambuRun(reporting, OLD)
        run.start_from_card(name.format(id=project.id))
        run.run()

        job = await watched.follow(run)

        assert db_session.get(File, job.file_id).sha256 == SENTINEL_FILE_HASH

    @FAMILIES
    @pytest.mark.asyncio
    async def test_leaves_a_revision_in_the_trash_alone(
        self, watched, db_session, reporting
    ):
        binned = build_file(
            db_session,
            build_model(db_session, "Cube"),
            file_type=FileType.GCODE,
            filename="My cube.gcode.3mf",
            sha256=SHA,
            trashed=True,
        )
        run = BambuRun(reporting, OLD)
        run.start_from_card(delivered(binned))
        run.run()

        assert (await watched.follow(run)).file_id != binned.id

    @FAMILIES
    @pytest.mark.asyncio
    async def test_leaves_a_model_in_the_trash_alone(
        self, watched, db_session, project, reporting
    ):
        trash.soft_delete_model(db_session, db_session.get(Model, project.model_id))
        run = BambuRun(reporting, OLD)
        run.start_from_card(delivered(project))
        run.run()

        assert (await watched.follow(run)).file_id != project.id

    @pytest.mark.asyncio
    async def test_believes_the_address_over_a_name_that_fits(self, watched, project):
        run = BambuRun(Reporting.EVERYTHING, OLD)
        run.start_from_card("vase.gcode.3mf", title=delivered(project, ending=""))
        run.run()

        assert (await watched.follow(run)).file_id != project.id
