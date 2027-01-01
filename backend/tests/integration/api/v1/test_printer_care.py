"""What each printer needs, from the hours it really printed.

An operator greases a machine because this page says so. When this goes red a
printer runs past its care unnoticed, is called overdue for work it never did,
or shows its history to someone who does not look after it.
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.time import utcnow
from app.db.models import MaintenanceCare, PrinterRole, PrintJobState
from tests._statements import StatementLog
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_print_job,
    build_printer_maintenance_log,
    build_printer_maintenance_window,
    grant_printer_role,
)

CARE = "/api/v1/fleet/maintenance"
INTERVALS = f"{CARE}/intervals"
SERVICES = f"{CARE}/services"
NOW = datetime(2026, 5, 10, 12)
ENDED = NOW - timedelta(days=1)
HOUR = 3600


@pytest.fixture
def printer(make_printer):
    return make_printer("Voron")


@pytest.fixture
def artifact(db_session):
    file = a_gcode_artifact(db_session)
    build_metadata(db_session, file, estimated_time_s=5 * HOUR)
    return file


@pytest.fixture
def printed(db_session, printer, artifact):
    def build(hours=None, *, days_ago=1, state=PrintJobState.COMPLETED, **overrides):
        return build_print_job(
            db_session,
            overrides.pop("file", artifact),
            printer=printer,
            state=state,
            actual_duration_s=None if hours is None else round(hours * HOUR),
            finished_at=NOW - timedelta(days=days_ago),
            **overrides,
        )

    return build


@pytest.fixture
def serviced(db_session, printer):
    def build(category, *, days_ago, **overrides):
        return build_printer_maintenance_log(
            db_session,
            printer,
            category=category,
            performed_at=NOW - timedelta(days=days_ago),
            **overrides,
        )

    return build


@pytest.fixture
def read(client: TestClient, auth_headers):
    def ask(path=CARE, **params):
        response = client.get(path, headers=auth_headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    return ask


@pytest.fixture
def caretaker(make_user, headers_for, db_session, printer):
    """Someone who looks after this printer without administering PrintStash."""
    user = make_user()
    grant_printer_role(db_session, user, printer, PrinterRole.ADMIN)
    return headers_for(user, scope="admin")


@pytest.fixture
def onlooker(make_user, headers_for, db_session, printer):
    user = make_user()
    grant_printer_role(db_session, user, printer, PrinterRole.CONTROL)
    return headers_for(user, scope="admin")


class TestPrintHours:
    @pytest.mark.parametrize(
        ("job", "hours"),
        [
            pytest.param({"hours": 2.5}, 2.5, id="measured"),
            pytest.param({"hours": None}, 5, id="finished-without-a-measure"),
            pytest.param(
                {"hours": None, "started_at": ENDED - timedelta(hours=2)},
                2,
                id="finished-as-observed",
            ),
            pytest.param(
                {
                    "hours": None,
                    "started_at": ENDED - timedelta(hours=48),
                    "start_time_known": False,
                },
                5,
                id="first-seen-under-way",
            ),
            pytest.param(
                {
                    "hours": None,
                    "started_at": ENDED - timedelta(hours=48),
                    "finish_time_known": False,
                },
                5,
                id="end-heard-late",
            ),
            pytest.param(
                {"hours": 1, "started_at": ENDED - timedelta(hours=2)},
                1,
                id="measured-over-observed",
            ),
            pytest.param(
                {"hours": 0, "started_at": ENDED - timedelta(hours=2)},
                0,
                id="measured-zero",
            ),
            pytest.param(
                {"hours": None, "started_at": ENDED}, 5, id="finished-at-once"
            ),
            pytest.param(
                {"hours": None, "started_at": ENDED + timedelta(hours=1)},
                5,
                id="reversed-clock",
            ),
            pytest.param(
                {
                    "hours": None,
                    "started_at": ENDED - timedelta(hours=2),
                    "state": PrintJobState.FAILED,
                },
                0,
                id="stopped-as-observed",
            ),
            pytest.param(
                {"hours": 1, "state": PrintJobState.FAILED}, 1, id="failed-part-way"
            ),
            pytest.param(
                {"hours": None, "state": PrintJobState.CANCELLED},
                0,
                id="stopped-without-a-measure",
            ),
            pytest.param(
                {"hours": 1, "state": PrintJobState.PRINTING}, 0, id="still-printing"
            ),
            pytest.param({"hours": 1, "deleted_at": NOW}, 0, id="deleted-print"),
            pytest.param(
                {"hours": None, "start_requested_at": None}, 0, id="only-sent"
            ),
        ],
    )
    def test_counts_what_the_printer_worked(self, read, printed, job, hours) -> None:
        printed(**job)

        assert read()["printers"][0]["print_hours"] == hours

    def test_does_not_estimate_a_print_seen_for_under_a_second(
        self, read, printed
    ) -> None:
        printed(None, started_at=ENDED - timedelta(milliseconds=400))

        assert read()["printers"][0]["print_hours"] <= 1 / HOUR

    def test_keeps_the_hours_of_a_deleted_model(
        self, read, printed, db_session, artifact
    ) -> None:
        printed(3)
        db_session.execute(
            text("UPDATE models SET deleted_at = CURRENT_TIMESTAMP WHERE id = :id"),
            {"id": artifact.model_id},
        )
        db_session.commit()

        assert read()["printers"][0]["print_hours"] == 3

    def test_lists_a_printer_that_never_printed(self, read, printer) -> None:
        assert read()["printers"] == [
            {"printer_id": printer.id, "print_hours": 0, "cares": []}
        ]


class TestHoursSinceCare:
    def test_counts_the_prints_after_the_last_service(
        self, read, printed, serviced
    ) -> None:
        for days_ago, hours in ((30, 100), (8, 20), (2, 3)):
            printed(hours, days_ago=days_ago)
        serviced("nozzle", days_ago=20)
        serviced("nozzle", days_ago=5)
        serviced("belts", days_ago=20)

        [printer] = read()["printers"]

        assert printer["print_hours"] == 123
        assert printer["cares"] == [
            {
                "care": "belts",
                "last_done_at": "2026-04-20T12:00:00Z",
                "print_hours_since": 23,
            },
            {
                "care": "nozzle",
                "last_done_at": "2026-05-05T12:00:00Z",
                "print_hours_since": 3,
            },
        ]

    def test_counts_an_observed_print_after_the_service(
        self, read, printed, serviced
    ) -> None:
        for days_ago in (8, 2):
            printed(
                None,
                days_ago=days_ago,
                started_at=NOW - timedelta(days=days_ago, hours=2),
            )
        serviced("nozzle", days_ago=5)

        [printer] = read()["printers"]

        assert printer["print_hours"] == 4
        assert printer["cares"][0]["print_hours_since"] == 2

    def test_reads_a_category_someone_wrote_with_a_capital(
        self, read, serviced
    ) -> None:
        serviced("Lubrication", days_ago=3)

        assert [care["care"] for care in read()["printers"][0]["cares"]] == [
            "lubrication"
        ]

    def test_leaves_out_a_care_nobody_recorded(self, read, printed, serviced) -> None:
        printed(900)
        serviced("Fan cleaned", days_ago=3)

        assert read()["printers"][0]["cares"] == []

    def test_a_deleted_record_counts_from_the_one_before(
        self, read, printed, serviced
    ) -> None:
        printed(10, days_ago=8)
        serviced("nozzle", days_ago=20)
        serviced("nozzle", days_ago=5, deleted_at=NOW)

        assert read()["printers"][0]["cares"][0]["print_hours_since"] == 10


class TestIntervals:
    def test_starts_from_the_usual_intervals(self, read) -> None:
        assert read()["intervals"] == [
            {"care": "lubrication", "print_hours": 500},
            {"care": "belts", "print_hours": 800},
            {"care": "nozzle", "print_hours": 300},
        ]

    def test_keeps_the_intervals_someone_chose(
        self, client, auth_headers, read
    ) -> None:
        for hours in (150, 200):
            changed = client.patch(
                INTERVALS, headers=auth_headers, json={"print_hours": {"nozzle": hours}}
            )
            assert changed.status_code == 200, changed.text

        assert changed.json() == read()["intervals"]
        assert read()["intervals"] == [
            {"care": "lubrication", "print_hours": 500},
            {"care": "belts", "print_hours": 800},
            {"care": "nozzle", "print_hours": 200},
        ]

    @pytest.mark.parametrize(
        "print_hours", [{}, {"nozzle": 0}, {"nozzle": 100_001}, {"paint": 10}]
    )
    def test_refuses_an_interval_it_cannot_count(
        self, client, auth_headers, print_hours
    ) -> None:
        response = client.patch(
            INTERVALS, headers=auth_headers, json={"print_hours": print_hours}
        )

        assert response.status_code == 422

    def test_belongs_to_the_administrator(self, client, caretaker) -> None:
        response = client.patch(
            INTERVALS, headers=caretaker, json={"print_hours": {"nozzle": 10}}
        )

        assert response.status_code == 403


class TestPlanned:
    def test_lists_what_is_still_ahead(self, read, printer, db_session) -> None:
        now = utcnow()
        for reason, start in (("later", 5), ("running", -1), ("over", -9)):
            build_printer_maintenance_window(
                db_session,
                printer,
                reason=reason,
                starts_at=now + timedelta(hours=start),
                ends_at=now + timedelta(hours=start + 3),
            )
        build_printer_maintenance_window(
            db_session, printer, reason="removed", deleted_at=now
        )

        assert [window["reason"] for window in read()["planned"]] == [
            "running",
            "later",
        ]


class TestServices:
    def test_pages_from_the_newest(self, read, serviced) -> None:
        for days_ago in (9, 1, 4):
            serviced(f"{days_ago} days ago", days_ago=days_ago)

        first, rest = read(SERVICES, limit=2), read(SERVICES, limit=2, offset=2)

        assert [row["category"] for row in first["items"]] == [
            "1 days ago",
            "4 days ago",
        ]
        assert [row["category"] for row in rest["items"]] == ["9 days ago"]
        assert first["total"] == rest["total"] == 3

    def test_reads_one_printer(
        self, read, printer, serviced, make_printer, db_session
    ) -> None:
        serviced("belts", days_ago=1)
        build_printer_maintenance_log(db_session, make_printer("Prusa"))

        page = read(SERVICES, printer_id=printer.id)

        assert [row["category"] for row in page["items"]] == ["belts"]
        assert page["total"] == 1

    def test_records_one_visit_as_one_entry_for_each_care(
        self, client, caretaker, printer, read, printed
    ) -> None:
        printed(7, days_ago=1)

        recorded = client.post(
            f"/api/v1/fleet/printers/{printer.id}/services",
            headers=caretaker,
            json={
                "done": ["belts", " nozzle ", "belts"],
                "performed_at": "2026-05-08T12:00:00Z",
            },
        )

        assert recorded.status_code == 201, recorded.text
        assert [(row["category"], row["note"]) for row in recorded.json()] == [
            ("belts", None),
            ("nozzle", None),
        ]
        assert {row["performed_at"] for row in recorded.json()} == {
            "2026-05-08T12:00:00Z"
        }
        assert [
            (care["care"], care["print_hours_since"])
            for care in read()["printers"][0]["cares"]
        ] == [("belts", 7), ("nozzle", 7)]

    def test_dates_a_visit_now_unless_told(self, client, caretaker, printer) -> None:
        before = utcnow()

        [recorded] = client.post(
            f"/api/v1/fleet/printers/{printer.id}/services",
            headers=caretaker,
            json={"done": ["Fan cleaned"], "note": " Dusty "},
        ).json()

        assert recorded["note"] == "Dusty"
        performed_at = datetime.fromisoformat(recorded["performed_at"])
        assert before <= performed_at <= utcnow()

    @pytest.mark.parametrize(
        "body",
        [
            {"done": []},
            {"done": [" "]},
            {"done": ["belts"], "note": " "},
            {"done": [str(name) for name in range(9)]},
        ],
    )
    def test_refuses_an_empty_record(self, client, caretaker, printer, body) -> None:
        response = client.post(
            f"/api/v1/fleet/printers/{printer.id}/services",
            headers=caretaker,
            json=body,
        )

        assert response.status_code == 422

    def test_reports_a_printer_that_does_not_exist(self, client, auth_headers) -> None:
        response = client.post(
            "/api/v1/fleet/printers/99999/services",
            headers=auth_headers,
            json={"done": ["belts"]},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "printer_not_found"


class TestWhoLooksAfterAPrinter:
    def test_a_caretaker_sees_only_their_printers(
        self, client, caretaker, printer, make_printer, db_session
    ) -> None:
        other = make_printer("Prusa")
        for machine in (printer, other):
            build_printer_maintenance_log(db_session, machine)
            build_printer_maintenance_window(db_session, machine)

        care = client.get(CARE, headers=caretaker).json()
        services = client.get(SERVICES, headers=caretaker).json()

        assert [row["printer_id"] for row in care["printers"]] == [printer.id]
        assert [row["printer_id"] for row in care["planned"]] == [printer.id]
        assert [row["printer_id"] for row in services["items"]] == [printer.id]
        assert services["total"] == 1

    def test_someone_who_only_uses_a_printer_sees_none(
        self, client, onlooker, printer, serviced
    ) -> None:
        serviced("belts", days_ago=1)

        assert client.get(CARE, headers=onlooker).json()["printers"] == []
        assert client.get(SERVICES, headers=onlooker).json() == {
            "items": [],
            "total": 0,
        }

    def test_someone_who_only_uses_a_printer_cannot_service_it(
        self, client, onlooker, printer
    ) -> None:
        asked = client.get(
            SERVICES, headers=onlooker, params={"printer_id": printer.id}
        )
        recorded = client.post(
            f"/api/v1/fleet/printers/{printer.id}/services",
            headers=onlooker,
            json={"done": ["belts"]},
        )

        assert asked.status_code == recorded.status_code == 403


class TestScale:
    def test_reads_a_larger_fleet_in_the_same_statements(
        self, read, make_printer, db_session, artifact
    ) -> None:
        def add(count):
            for _ in range(count):
                machine = make_printer()
                build_print_job(db_session, artifact, printer=machine)
                for care in MaintenanceCare:
                    build_printer_maintenance_log(db_session, machine, category=care)

        log = StatementLog()
        add(2)
        with log.recording():
            read()
        few = log.count
        add(10)
        with log.recording():
            read()

        assert log.count == few
