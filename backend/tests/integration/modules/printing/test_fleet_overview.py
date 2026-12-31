"""Home puts a suspected failure first, for people who may see that printer.

A print that is failing now is worth more attention than anything that waits.
When this goes red the alert hides behind paused printers, or names a printer or
a Model to someone who has no access to it.
"""

import pytest

from app.db.models import PrinterRole, PrinterStatus, PrintJob, PrintJobState
from app.modules.printing.fleet_overview import read_overview


@pytest.fixture
def printer(make_printer):
    return make_printer("Voron", status=PrinterStatus.PRINTING)


@pytest.fixture
def alert(printer, make_model, make_file, make_print_job, make_failure_alert):
    job = make_print_job(
        make_file(make_model("Benchy")), printer=printer, state=PrintJobState.PRINTING
    )
    return make_failure_alert(job)


class TestReadOverview:
    def test_a_suspected_failure_comes_first(
        self, db_session, make_user, make_printer, printer, alert
    ) -> None:
        make_printer(status=PrinterStatus.ERROR)

        attention = read_overview(db_session, make_user(superuser=True)).attention

        assert [item.kind for item in attention] == ["failure_suspected", "error"]
        assert attention[0].printer.name == "Voron"
        assert attention[0].job.model.name == "Benchy"

    def test_a_viewer_sees_it_without_the_private_model(
        self, db_session, make_user, grant_printer_role, printer, alert
    ) -> None:
        viewer = make_user()
        grant_printer_role(viewer, printer, PrinterRole.VIEW)

        (item,) = read_overview(db_session, viewer).attention

        assert (item.kind, item.job.model) == ("failure_suspected", None)

    def test_a_printer_without_access_stays_hidden(
        self, db_session, make_user, alert
    ) -> None:
        assert read_overview(db_session, make_user()).attention == []

    def test_an_alert_of_a_finished_print_is_gone(
        self, db_session, make_user, alert
    ) -> None:
        db_session.get(PrintJob, alert.job_id).state = PrintJobState.COMPLETED
        db_session.commit()

        assert read_overview(db_session, make_user(superuser=True)).attention == []
