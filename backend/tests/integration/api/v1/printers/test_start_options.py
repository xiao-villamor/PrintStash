"""What a person decides about a Bambu print when it starts, over HTTP.

A model that cannot carry out an option refuses it before a job exists, because
a printer that ignores it would leave the person believing it happened. Options
belong to one printer: a job that moves keeps only those the new one supports.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlmodel import select

from app.db.models import (
    FileType,
    PrinterFile,
    PrinterProvider,
    PrintJob,
    PrintJobStartOption,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.factories.stock_reservations import build_sliced_demand
from tests.fixtures.three_mf_projects import build_sliced_project

QUEUE = "/api/v1/fleet/queue"
BATCH = "/api/v1/fleet/batches"
A1 = "039000000000001"
P1S = "01P00A000000001"
A2L = "26A000000000001"


def _bambu(db_session, serial):
    return build_printer(
        db_session,
        name=f"Bambu {serial[:3]}",
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="192.0.2.10",
        bambu_serial=serial,
        bambu_access_code="12345678",
    )


def _chosen(db_session, job_id):
    db_session.expire_all()
    rows = db_session.exec(
        select(PrintJobStartOption).where(PrintJobStartOption.job_id == job_id)
    )
    return {row.option.value: row.enabled for row in rows}


@pytest.fixture
def project(db_session):
    artifact = build_file(
        db_session,
        build_model(db_session),
        filename="project.gcode.3mf",
        file_type=FileType.GCODE,
    )
    get_backend().write_bytes(build_sliced_project(), artifact.path)
    build_sliced_demand(db_session, artifact, 1, {0: 12})
    return artifact


@pytest.fixture
def queue(client, auth_headers, project):
    """Queue plate 1 of the project with the given options."""

    def request(printer, options, headers=None, **fields):
        return client.post(
            QUEUE,
            headers={**auth_headers, **(headers or {})},
            json={
                "file_id": project.id,
                "plate_index": 1,
                "printer_id": printer.id,
                "start_options": options,
                **fields,
            },
        )

    return request


class TestPrinterRead:
    @pytest.mark.parametrize(
        ("serial", "offered"),
        [
            (P1S, ["bed_levelling", "timelapse"]),
            (A1, ["bed_levelling", "flow_calibration", "timelapse"]),
            ("ZZZ000000000001", []),
        ],
    )
    def test_offers_what_the_model_can_do(
        self, client, auth_headers, db_session, serial, offered
    ):
        printer = _bambu(db_session, serial)

        shown = client.get(f"/api/v1/printers/{printer.id}", headers=auth_headers)

        assert shown.json()["start_options"] == offered

    def test_offers_nothing_on_another_kind_of_printer(
        self, client, auth_headers, db_session
    ):
        printer = build_printer(db_session, name="Ender")

        shown = client.get(f"/api/v1/printers/{printer.id}", headers=auth_headers)

        assert shown.json()["start_options"] == []


class TestQueue:
    def test_remembers_only_what_was_chosen(self, db_session, queue):
        reply = queue(_bambu(db_session, P1S), {"timelapse": False})

        assert reply.status_code == 201, reply.text
        assert _chosen(db_session, reply.json()["id"]) == {"timelapse": False}

    def test_repeats_a_lost_reply_without_a_second_job(self, db_session, queue):
        printer = _bambu(db_session, P1S)
        key = {"Idempotency-Key": str(uuid4())}

        first = queue(printer, {"timelapse": True}, key)
        again = queue(printer, {"timelapse": True}, key)
        other = queue(printer, {"timelapse": False}, key)

        assert first.json()["id"] == again.json()["id"]
        assert (other.status_code, other.json()["detail"]) == (
            409,
            "enqueue_request_conflict",
        )

    def test_refuses_an_option_the_model_lacks(self, db_session, queue):
        reply = queue(_bambu(db_session, P1S), {"flow_calibration": True})

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "start_option_unsupported",
        )
        assert db_session.exec(select(PrintJob)).all() == []

    def test_refuses_an_option_for_a_printer_chosen_later(self, db_session, queue):
        reply = queue(
            _bambu(db_session, P1S),
            {"timelapse": True},
            strategy="least_busy",
            printer_id=None,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "start_option_unsupported",
        )

    def test_refuses_a_value_that_is_not_yes_or_no(self, db_session, queue):
        reply = queue(_bambu(db_session, P1S), {"timelapse": "auto"})

        assert reply.status_code == 422


class TestUpdate:
    def test_a_moved_job_keeps_what_its_new_printer_supports(
        self, client, auth_headers, db_session, queue
    ):
        job = queue(
            _bambu(db_session, A1), {"flow_calibration": True, "timelapse": True}
        ).json()

        moved = client.patch(
            f"{QUEUE}/{job['id']}",
            headers=auth_headers,
            json={
                "printer_id": _bambu(db_session, A2L).id,
                "expected_updated_at": job["updated_at"],
            },
        )

        assert moved.status_code == 200, moved.text
        assert _chosen(db_session, job["id"]) == {"timelapse": True}


class TestBatch:
    def test_every_copy_keeps_the_choice(
        self, client, auth_headers, db_session, project
    ):
        reply = client.post(
            BATCH,
            headers=auth_headers,
            json={
                "file_id": project.id,
                "plate_index": 1,
                "quantity": 2,
                "strategy": "manual",
                "printer_id": _bambu(db_session, P1S).id,
                "start_options": {"timelapse": True},
            },
        )

        assert reply.status_code == 201, reply.text
        assert [_chosen(db_session, job["id"]) for job in reply.json()["jobs"]] == [
            {"timelapse": True},
            {"timelapse": True},
        ]


class TestSend:
    def test_refuses_before_anything_is_uploaded(
        self, client, auth_headers, db_session, project
    ):
        printer = _bambu(db_session, P1S)

        reply = client.post(
            f"/api/v1/printers/{printer.id}/send",
            headers=auth_headers,
            json={
                "file_id": project.id,
                "plate_index": 1,
                "start_print": True,
                "start_options": {"first_layer_inspection": True},
            },
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "start_option_unsupported",
        )
        assert db_session.exec(select(PrintJob)).all() == []


class TestStartFile:
    def test_refuses_options_for_a_plain_text_print(
        self, client, auth_headers, db_session
    ):
        printer = _bambu(db_session, P1S)
        db_session.add(
            PrinterFile(
                printer_id=printer.id,
                remote_filename="part.gcode",
                matched_by="external",
            )
        )
        db_session.commit()

        reply = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={
                "remote_filename": "part.gcode",
                "start_options": {"timelapse": True},
            },
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "start_option_unsupported",
        )
