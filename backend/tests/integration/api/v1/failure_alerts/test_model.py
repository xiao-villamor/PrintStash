"""An administrator installs Obico's model, sees how it goes, and removes it.

The model watches as soon as it is installed. When this goes red PrintStash
downloads without being asked, hides why it could not, or keeps watching (and
keeps the file) after someone chose otherwise.
"""

import pytest
from sqlmodel import select

from app.db.models import (
    FailureDetector,
    Job,
    JobKind,
    JobState,
    PrinterFailureSettings,
)
from app.db.models.failure_alerts import DetectorKind, FailureSensitivity
from app.modules.printing import cameras
from app.modules.printing.failure_alerts.model import jobs, release
from tests.factories.failure_alerts import build_failure_detector
from tests.fixtures.failure_model import failure_model as _failure_model  # noqa: F401

DETECTOR = "/api/v1/failure-detector"
MODEL = f"{DETECTOR}/model"
SERVER = {
    "url": "http://obico-ml:3333",
    "photo_base_url": "http://printstash:8000",
}


@pytest.fixture
def installed(client, auth_headers, failure_model, work_engine) -> None:
    """The model, downloaded and watching."""
    assert client.post(MODEL, headers=auth_headers).status_code == 202
    work_engine.drain()


@pytest.fixture
def state(client, auth_headers):
    return lambda: client.get(DETECTOR, headers=auth_headers).json()


@pytest.fixture
def switches(db_session):
    """Each printer whose switch was set, and how."""

    def read() -> dict[int, bool]:
        db_session.expire_all()
        rows = db_session.exec(select(PrinterFailureSettings)).all()
        return {row.printer_id: row.enabled for row in rows}

    return read


class TestInstallFailureModel:
    def test_answers_before_the_download_starts(
        self, client, auth_headers, failure_model
    ) -> None:
        response = client.post(MODEL, headers=auth_headers)

        assert response.status_code == 202, response.text
        body = response.json()
        assert body["detector"] is None
        assert body["model"]["installation"]["state"] == "installing"
        assert failure_model.asked == []

    def test_watches_once_installed(self, installed, state, failure_model) -> None:
        assert state()["detector"] == {
            "kind": "model",
            "problem": None,
            "checked_at": None,
        }
        assert state()["model"]["installation"] is None
        assert failure_model.release.installed

    def test_says_how_far_the_download_is(
        self, client, auth_headers, failure_model, work_engine, db_session, monkeypatch
    ) -> None:
        monkeypatch.setattr(jobs, "REPORT_EVERY_S", 0)
        asked = client.post(MODEL, headers=auth_headers)
        assert asked.status_code == 202

        work_engine.drain()

        kind = select(Job.id).where(Job.kind == JobKind.PRINTING_FAILURE_MODEL)
        job = db_session.exec(kind).one()
        seen = client.get(f"/api/v1/jobs/{job}", headers=auth_headers).json()
        assert seen["processed"] == seen["total"] == failure_model.release.size

    @pytest.mark.parametrize("moment", ["downloading", "proving"])
    def test_stops_when_it_is_cancelled(
        self,
        client,
        auth_headers,
        failure_model,
        work_engine,
        state,
        db_session,
        monkeypatch,
        moment,
    ) -> None:
        client.post(MODEL, headers=auth_headers)
        kind = select(Job.id).where(Job.kind == JobKind.PRINTING_FAILURE_MODEL)
        job = db_session.exec(kind).one()

        def cancel(*_arguments) -> list[float]:
            client.post(f"/api/v1/jobs/{job}/cancel", headers=auth_headers)
            return []

        if moment == "downloading":
            failure_model.before_reply = cancel
        else:
            monkeypatch.setattr(jobs.model_process, "confidences", cancel)

        work_engine.drain()

        assert state()["detector"] is None

    def test_asking_twice_downloads_once(
        self, client, auth_headers, failure_model, db_session
    ) -> None:
        client.post(MODEL, headers=auth_headers)

        response = client.post(MODEL, headers=auth_headers)

        assert response.status_code == 202, response.text
        kinds = select(Job.id).where(Job.kind == JobKind.PRINTING_FAILURE_MODEL)
        assert len(db_session.exec(kinds).all()) == 1

    def test_says_why_it_failed(
        self, client, auth_headers, failure_model, work_engine, state
    ) -> None:
        failure_model.offline = True
        client.post(MODEL, headers=auth_headers)

        work_engine.drain()

        assert state()["detector"] is None
        assert state()["model"]["installation"] == {
            "state": "failed",
            "problem": "download_failed",
        }

    def test_a_later_attempt_clears_the_failure(
        self, client, auth_headers, failure_model, work_engine, state
    ) -> None:
        failure_model.offline = True
        client.post(MODEL, headers=auth_headers)
        work_engine.drain()
        failure_model.offline = False

        client.post(MODEL, headers=auth_headers)
        work_engine.drain()

        assert state()["detector"]["kind"] == "model"
        assert state()["model"]["installation"] is None

    def test_a_model_that_does_not_run_here_never_watches(
        self, client, auth_headers, failure_model, work_engine, state, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "app.modules.printing.failure_alerts.model.process.MEMORY_BYTES", 1024**2
        )
        client.post(MODEL, headers=auth_headers)

        work_engine.drain()

        assert state()["detector"] is None
        assert state()["model"]["installation"]["problem"] == "does_not_run"

    def test_a_download_that_a_restart_lost_can_be_asked_again(
        self, make_job, state, monkeypatch
    ) -> None:
        monkeypatch.setattr(release, "available", lambda: True)
        make_job(
            kind=JobKind.PRINTING_FAILURE_MODEL,
            state=JobState.FAILED,
            subject="failure-model",
            error="worker_lost",
        )

        assert state()["model"]["installation"]["problem"] == "interrupted"

    def test_is_not_installing_once_it_is_in_use(
        self, make_job, state, monkeypatch, db_session
    ) -> None:
        monkeypatch.setattr(release, "available", lambda: True)
        build_failure_detector(db_session, kind=DetectorKind.MODEL)
        make_job(
            kind=JobKind.PRINTING_FAILURE_MODEL,
            state=JobState.RUNNING,
            subject="failure-model",
        )

        assert state()["model"]["installation"] is None

    def test_a_cancelled_download_changes_nothing(
        self, client, auth_headers, failure_model, work_engine, state
    ) -> None:
        client.put(DETECTOR, json=SERVER, headers=auth_headers)
        begun = client.post(MODEL, headers=auth_headers).json()
        job = begun["model"]["installation"]["job_id"]

        cancelled = client.post(f"/api/v1/jobs/{job}/cancel", headers=auth_headers)
        work_engine.drain()

        assert cancelled.is_success, cancelled.text
        assert state()["detector"]["kind"] == "server"
        assert state()["model"]["installation"] is None
        assert not failure_model.release.installed

    def test_takes_over_from_a_server_with_its_token(
        self, client, auth_headers, failure_model, work_engine, db_session
    ) -> None:
        client.put(
            DETECTOR,
            json={**SERVER, "access_token": "detector-token"},
            headers=auth_headers,
        )

        client.post(MODEL, headers=auth_headers)
        work_engine.drain()

        db_session.expire_all()
        row = db_session.get_one(FailureDetector, 1)
        assert (row.kind, row.url, row.access_token) == (DetectorKind.MODEL, None, None)

    def test_is_refused_where_it_cannot_run(
        self, client, auth_headers, monkeypatch, db_session
    ) -> None:
        monkeypatch.setattr(release, "available", lambda: False)

        response = client.post(MODEL, headers=auth_headers)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "failure_model_unavailable",
        )
        assert db_session.exec(select(Job.id)).all() == []

    def test_is_only_for_administrators(
        self, client, make_user, headers_for, failure_model
    ) -> None:
        response = client.post(MODEL, headers=headers_for(make_user()))

        assert response.status_code == 403


class TestStopUsingTheModel:
    def test_removing_it_deletes_the_file(
        self, client, auth_headers, installed, failure_model, state
    ) -> None:
        response = client.delete(DETECTOR, headers=auth_headers)

        assert response.status_code == 204
        assert state()["detector"] is None
        assert not failure_model.release.path.exists()

    def test_a_server_takes_its_place(
        self, client, auth_headers, installed, failure_model
    ) -> None:
        response = client.put(DETECTOR, json=SERVER, headers=auth_headers)

        assert response.json()["detector"]["kind"] == "server"
        assert not failure_model.release.path.exists()


class TestPrintersWatchedByDefault:
    @pytest.fixture
    def add_camera(self, client, auth_headers, monkeypatch):
        monkeypatch.setattr(cameras, "_normalize_direct_url", lambda url: url)

        def add(printer, **values):
            response = client.post(
                f"/api/v1/printers/{printer.id}/cameras",
                json={
                    "name": "Side",
                    "kind": "http_snapshot",
                    "url": "http://192.168.1.20/snapshot.jpg",
                }
                | values,
                headers=auth_headers,
            )
            assert response.status_code == 201, response.text
            return response.json()

        return add

    def test_installing_watches_the_printers_with_a_camera(
        self,
        client,
        auth_headers,
        failure_model,
        work_engine,
        make_printer,
        make_printer_camera,
        make_failure_settings,
        switches,
    ) -> None:
        seen, opted_out, blind, camera_off = (make_printer() for _ in range(4))
        for printer in (seen, opted_out):
            make_printer_camera(printer.id)
        make_printer_camera(seen.id, name="Second")
        make_printer_camera(camera_off.id, enabled=False)
        make_failure_settings(opted_out, enabled=False)

        client.post(MODEL, headers=auth_headers)
        work_engine.drain()

        assert switches() == {seen.id: True, opted_out.id: False}

    def test_a_new_camera_is_watched_from_the_start(
        self, installed, make_printer, add_camera, switches, db_session
    ) -> None:
        printer = make_printer()

        add_camera(printer)

        assert switches() == {printer.id: True}
        settings = db_session.get_one(PrinterFailureSettings, printer.id)
        assert settings.sensitivity is FailureSensitivity.NORMAL

    def test_a_camera_turned_on_later_is_watched_too(
        self, client, auth_headers, installed, make_printer, add_camera, switches
    ) -> None:
        printer = make_printer()
        camera = add_camera(printer, enabled=False)
        before = switches()

        client.patch(
            f"/api/v1/printers/{printer.id}/cameras/{camera['id']}",
            json={"enabled": True},
            headers=auth_headers,
        )

        assert (before, switches()) == ({}, {printer.id: True})

    @pytest.mark.parametrize("server", [True, False])
    def test_a_new_camera_is_not_watched_without_the_model(
        self, make_failure_detector, make_printer, add_camera, switches, server
    ) -> None:
        if server:
            make_failure_detector()

        add_camera(make_printer())

        assert switches() == {}
