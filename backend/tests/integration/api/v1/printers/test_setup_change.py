"""A printer changes its named setup in place, but never under an open start.

The setup decides how the printer's answer to a start is read. A start sent under
one setup and judged under another could free a printer that is already printing.
"""

import pytest

from app.db.models import Printer, PrintJob, PrintJobState
from app.modules.printing import dispatch_leases

pytestmark = pytest.mark.usefixtures("threaded_hub_db")


@pytest.fixture
def generic(make_printer) -> Printer:
    return make_printer(name="Kobra", moonraker_url="http://printer.invalid:7125")


@pytest.fixture
def change(client, auth_headers, generic):
    def patch(**fields):
        return client.patch(
            f"/api/v1/printers/{generic.id}", headers=auth_headers, json=fields
        )

    return patch


@pytest.fixture
def open_start(db_session, generic, make_model, make_file, make_print_job):
    """Reserve the printer for one start, in the state a caller names."""

    def reserve(state: PrintJobState, error: str | None = None) -> PrintJob:
        job = make_print_job(
            make_file(make_model(), filename="part.gcode"),
            printer=generic,
            source="vault",
            state=state,
            error=error,
        )
        assert dispatch_leases.acquire(db_session, generic.id, job.id)
        db_session.commit()
        return job

    return reserve


class TestSetupChange:
    @pytest.mark.parametrize(
        ("state", "error"),
        [
            pytest.param(PrintJobState.UPLOADING, None, id="reserved"),
            pytest.param(
                PrintJobState.FAILED, dispatch_leases.OUTCOME_UNKNOWN, id="uncertain"
            ),
        ],
    )
    def test_refuses_while_a_start_holds_the_printer(
        self, db_session, generic, change, open_start, state, error
    ):
        open_start(state, error)

        refused = change(provider_variant="anycubic_rinkhals", name="Renamed")

        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == "printer_setup_start_open"
        db_session.refresh(generic)
        assert (generic.provider_variant, generic.name) == (None, "Kobra")

    @pytest.mark.parametrize(
        "fields", [{"name": "Renamed"}, {"provider_variant": None, "name": "Renamed"}]
    )
    def test_an_open_start_leaves_other_settings_editable(
        self, change, open_start, fields
    ):
        open_start(PrintJobState.UPLOADING)

        saved = change(**fields)

        assert saved.status_code == 200, saved.text
        assert saved.json()["name"] == "Renamed"

    def test_changes_once_the_start_is_settled(self, db_session, change, open_start):
        job = open_start(PrintJobState.FAILED, dispatch_leases.OUTCOME_UNKNOWN)
        dispatch_leases.release(db_session, job.id)
        db_session.commit()

        saved = change(provider_variant="anycubic_rinkhals")

        assert saved.status_code == 200, saved.text
        assert saved.json()["provider_variant"] == "anycubic_rinkhals"

    def test_keeps_a_running_print_with_its_history(
        self, db_session, generic, change, make_model, make_file, make_print_job
    ):
        artifact = make_file(make_model(), filename="part.gcode")
        jobs = [
            make_print_job(artifact, printer=generic, source="vault", state=state)
            for state in (PrintJobState.COMPLETED, PrintJobState.PRINTING)
        ]

        saved = change(provider_variant="creality_k2")

        assert saved.status_code == 200, saved.text
        for job in jobs:
            db_session.refresh(job)
        assert [(job.printer_id, job.state) for job in jobs] == [
            (generic.id, PrintJobState.COMPLETED),
            (generic.id, PrintJobState.PRINTING),
        ]

    @pytest.mark.parametrize(
        ("fields", "listed"),
        [
            pytest.param({"provider_variant": "qidi"}, True, id="setup"),
            pytest.param(
                {
                    "provider_variant": "qidi",
                    "moonraker_url": "http://other.invalid:7125",
                },
                False,
                id="setup-and-address",
            ),
        ],
    )
    def test_keeps_the_files_of_the_same_machine(
        self, db_session, generic, change, make_printer_file, fields, listed
    ):
        file = make_printer_file(generic)

        assert change(**fields).status_code == 200

        db_session.refresh(file)
        assert (file.missing_since is None) is listed
