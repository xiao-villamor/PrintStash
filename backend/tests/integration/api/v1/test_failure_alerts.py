"""Who may set up failure alerts, see one, look at its photo and dismiss it.

The detector's address and token belong to the administrator, a printer's switch
to whoever manages it, and pictures only to people with camera access. When this
goes red someone sees a workshop they may not see, or a token leaves the server.
"""

from collections.abc import Callable
from datetime import timedelta

import pytest

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    FailureDetector,
    PrinterFailureSettings,
    PrinterRole,
    PrintFailureAlert,
    PrintFailureWatch,
    PrintJobState,
    PrintPhotoKind,
)
from app.db.models.failure_alerts import (
    DetectorProblem,
    FailureAlertState,
    FailureSensitivity,
    WatchProblem,
)
from app.modules.printing.failure_alerts import detector as detector_client
from app.modules.printing.failure_alerts import photos
from app.modules.printing.failure_alerts.detector import Detector
from app.modules.printing.failure_alerts.model import release
from app.modules.printing.failure_alerts.photos import DetectorPhoto

DETECTOR = "/api/v1/failure-detector"
SETTINGS = {
    "url": "http://obico-ml:3333/",
    "photo_base_url": "http://printstash:8000",
}


@pytest.fixture
def printer(make_printer):
    return make_printer("Voron")


@pytest.fixture
def path(printer) -> str:
    return f"/api/v1/printers/{printer.id}/failure-alerts"


@pytest.fixture
def printing(printer, make_model, make_file, make_print_job):
    return make_print_job(
        make_file(make_model()), printer=printer, state=PrintJobState.PRINTING
    )


@pytest.fixture
def member(make_user, headers_for, grant_printer_role, printer):
    """Headers of a user with one role on the printer and nothing else."""

    def headers(role: PrinterRole, **options):
        user = make_user()
        grant_printer_role(user, printer, role)
        return headers_for(user, **options)

    return headers


@pytest.fixture
def probed(monkeypatch: pytest.MonkeyPatch) -> list[Detector]:
    """Detectors that were contacted by a test, which all answer well."""
    asked: list[Detector] = []

    async def probe(target: Detector) -> None:
        asked.append(target)

    monkeypatch.setattr(detector_client, "probe", probe)
    return asked


class TestReadFailureDetector:
    def test_starts_without_one(self, client, auth_headers, monkeypatch) -> None:
        monkeypatch.setitem(_overlay, "public_url", "https://prints.example.test")
        monkeypatch.setattr(release, "available", lambda: True)

        response = client.get(DETECTOR, headers=auth_headers)

        assert response.json() == {
            "detector": None,
            "model": {
                "size_bytes": 202_223_918,
                "source_url": release.RELEASE.page,
                "installation": None,
            },
            "public_url": "https://prints.example.test",
        }

    def test_offers_no_model_where_it_cannot_run(
        self, client, auth_headers, monkeypatch
    ) -> None:
        monkeypatch.setattr(release, "available", lambda: False)

        response = client.get(DETECTOR, headers=auth_headers)

        assert response.json()["model"] is None

    def test_says_a_token_is_saved_without_showing_it(
        self, client, auth_headers, make_failure_detector
    ) -> None:
        make_failure_detector(access_token="detector-token")

        response = client.get(DETECTOR, headers=auth_headers)

        assert response.json()["detector"]["has_access_token"] is True
        assert "detector-token" not in response.text

    def test_shows_why_the_detector_stopped_answering(
        self, client, auth_headers, make_failure_detector
    ) -> None:
        make_failure_detector(problem=DetectorProblem.TIMEOUT, checked_at=utcnow())

        response = client.get(DETECTOR, headers=auth_headers)

        assert response.json()["detector"]["problem"] == "timeout"


class TestSaveFailureDetector:
    def test_saves_the_addresses_without_a_trailing_slash(
        self, client, auth_headers
    ) -> None:
        response = client.put(DETECTOR, json=SETTINGS, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["detector"] == {
            "kind": "server",
            "url": "http://obico-ml:3333",
            "photo_base_url": "http://printstash:8000",
            "has_access_token": False,
            "problem": None,
            "checked_at": None,
        }

    def test_encrypts_the_token(self, client, auth_headers, db_session) -> None:
        client.put(
            DETECTOR,
            json={**SETTINGS, "access_token": "detector-token"},
            headers=auth_headers,
        )

        connection = db_session.connection()
        stored = connection.exec_driver_sql(
            "SELECT access_token FROM failure_detector"
        ).scalar_one()
        assert "detector-token" not in stored
        assert db_session.get(FailureDetector, 1).access_token == "detector-token"

    @pytest.mark.parametrize(
        ("change", "token"),
        [
            pytest.param({}, "old-token", id="kept-when-omitted"),
            pytest.param({"access_token": None}, None, id="removed-with-null"),
            pytest.param({"access_token": "new-token"}, "new-token", id="replaced"),
            pytest.param({"url": "http://other:3333"}, None, id="not-sent-elsewhere"),
        ],
    )
    def test_decides_what_happens_to_the_saved_token(
        self, client, auth_headers, db_session, make_failure_detector, change, token
    ) -> None:
        make_failure_detector(url="http://obico-ml:3333", access_token="old-token")

        client.put(DETECTOR, json={**SETTINGS, **change}, headers=auth_headers)

        db_session.expire_all()
        assert db_session.get(FailureDetector, 1).access_token == token

    def test_forgets_the_problem_of_the_previous_settings(
        self, client, auth_headers, make_failure_detector
    ) -> None:
        make_failure_detector(problem=DetectorProblem.TIMEOUT, checked_at=utcnow())

        response = client.put(DETECTOR, json=SETTINGS, headers=auth_headers)

        assert response.json()["detector"]["problem"] is None

    @pytest.mark.parametrize("field", ["url", "photo_base_url"])
    @pytest.mark.parametrize(
        "address",
        [
            pytest.param("", id="empty"),
            pytest.param("obico-ml:3333", id="no-scheme"),
            pytest.param("file:///etc/passwd", id="file"),
            pytest.param("http://user:password@obico-ml", id="credentials"),
            pytest.param("http://obico-ml/?next=1", id="query"),
            pytest.param("http://" + "a" * 600, id="too-long"),
        ],
    )
    def test_refuses_an_address_it_cannot_use(
        self, client, auth_headers, db_session, field, address
    ) -> None:
        response = client.put(
            DETECTOR, json={**SETTINGS, field: address}, headers=auth_headers
        )

        assert response.status_code == 422, response.text
        assert db_session.get(FailureDetector, 1) is None


class TestRemoveFailureDetector:
    def test_removes_the_address_with_its_token(
        self, client, auth_headers, db_session, make_failure_detector
    ) -> None:
        make_failure_detector(access_token="detector-token")

        response = client.delete(DETECTOR, headers=auth_headers)

        db_session.expire_all()
        assert response.status_code == 204, response.text
        assert db_session.get(FailureDetector, 1) is None

    def test_removing_it_twice_is_not_an_error(self, client, auth_headers) -> None:
        assert client.delete(DETECTOR, headers=auth_headers).status_code == 204

    def test_stops_watching_at_once(
        self,
        client,
        auth_headers,
        db_session,
        make_failure_detector,
        make_failure_settings,
        make_failure_watch,
        make_failure_alert,
        printer,
        printing,
        work_engine,
    ) -> None:
        make_failure_detector()
        make_failure_settings(printer)
        make_failure_watch(printing, due=False)
        alert_id = make_failure_alert(printing).id

        client.delete(DETECTOR, headers=auth_headers)
        work_engine.drain()

        db_session.expire_all()
        ended = db_session.get(PrintFailureAlert, alert_id)
        assert ended.state is FailureAlertState.ENDED


class TestTestFailureDetector:
    def test_tries_the_draft_without_saving_it(
        self, client, auth_headers, db_session, probed
    ) -> None:
        response = client.post(f"{DETECTOR}/test", json=SETTINGS, headers=auth_headers)

        assert response.json() == {"problem": None}
        assert [target.url for target in probed] == ["http://obico-ml:3333"]
        assert db_session.get(FailureDetector, 1) is None

    def test_uses_the_saved_token_for_the_saved_address(
        self, client, auth_headers, make_failure_detector, probed
    ) -> None:
        make_failure_detector(url="http://obico-ml:3333", access_token="saved-token")

        client.post(f"{DETECTOR}/test", json=SETTINGS, headers=auth_headers)

        assert [target.access_token for target in probed] == ["saved-token"]

    def test_never_sends_the_saved_token_to_another_address(
        self, client, auth_headers, make_failure_detector, probed
    ) -> None:
        make_failure_detector(url="http://obico-ml:3333", access_token="saved-token")

        client.post(
            f"{DETECTOR}/test",
            json={**SETTINGS, "url": "http://collector:3333"},
            headers=auth_headers,
        )

        assert [target.access_token for target in probed] == [None]

    def test_reports_the_problem(self, client, auth_headers) -> None:
        response = client.post(
            f"{DETECTOR}/test",
            json={**SETTINGS, "url": "http://169.254.169.254"},
            headers=auth_headers,
        )

        assert response.json() == {"problem": "address_not_allowed"}


class TestDetectorAccess:
    @pytest.mark.parametrize(
        ("method", "suffix"),
        [("GET", ""), ("PUT", ""), ("DELETE", ""), ("POST", "/test")],
    )
    def test_only_an_administrator_manages_the_detector(
        self, client, user_headers, probed, method, suffix
    ) -> None:
        response = client.request(
            method,
            DETECTOR + suffix,
            json=SETTINGS if method in {"PUT", "POST"} else None,
            headers=user_headers(scope="admin"),
        )

        assert response.status_code == 403, response.text
        assert probed == []

    def test_a_visitor_sees_nothing(self, client) -> None:
        assert client.get(DETECTOR).status_code == 401


class TestTakeDetectorPhoto:
    def test_serves_a_photo_once_to_whoever_has_its_address(self, client) -> None:
        token = photos.publish(DetectorPhoto(b"a frame", "image/jpeg"))

        first = client.get(f"{DETECTOR}/photos/{token}")
        second = client.get(f"{DETECTOR}/photos/{token}")

        assert (first.status_code, first.content) == (200, b"a frame")
        assert second.status_code == 404

    def test_forbids_keeping_or_reinterpreting_the_photo(self, client) -> None:
        token = photos.publish(DetectorPhoto(b"a frame", "image/png"))

        response = client.get(f"{DETECTOR}/photos/{token}")

        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"

    def test_an_unknown_address_reveals_nothing(self, client) -> None:
        response = client.get(f"{DETECTOR}/photos/unknown")

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "photo_not_found"},
        )


class TestReadFailureAlerts:
    def test_a_printer_starts_switched_off(self, client, member, path) -> None:
        response = client.get(path, headers=member(PrinterRole.VIEW))

        assert response.json() == {
            "enabled": False,
            "sensitivity": "normal",
            "status": "not_configured",
            "checked_at": None,
            "alert": None,
        }

    @pytest.mark.parametrize(
        ("watch", "status"),
        [
            pytest.param({}, "starting", id="too-early-to-judge"),
            pytest.param({"watched_s": 600}, "watching", id="watching"),
            pytest.param(
                {"problem": WatchProblem.NO_CAMERA, "failures": 1},
                "no_camera",
                id="no-camera",
            ),
            pytest.param(
                {"problem": WatchProblem.CAMERA_UNAVAILABLE, "failures": 1},
                "camera_unavailable",
                id="camera-off",
            ),
            pytest.param(
                {"problem": WatchProblem.DETECTOR_UNAVAILABLE, "failures": 1},
                "detector_unavailable",
                id="detector-off",
            ),
            pytest.param(
                {"watched_s": 600, "due_at": utcnow() - timedelta(hours=1)},
                "delayed",
                id="photos-stopped",
            ),
        ],
    )
    def test_says_whether_the_print_is_really_watched(
        self,
        client,
        member,
        path,
        printer,
        printing,
        make_failure_detector,
        make_failure_settings,
        make_failure_watch,
        watch,
        status,
    ) -> None:
        make_failure_detector()
        make_failure_settings(printer)
        make_failure_watch(printing, due=False, **watch)

        response = client.get(path, headers=member(PrinterRole.VIEW))

        assert response.json()["status"] == status

    def test_waits_for_the_next_print(
        self,
        client,
        member,
        path,
        printer,
        make_failure_detector,
        make_failure_settings,
    ) -> None:
        make_failure_detector()
        make_failure_settings(printer)

        response = client.get(path, headers=member(PrinterRole.VIEW))

        assert response.json()["status"] == "idle"

    def test_a_paused_print_is_not_watched(
        self,
        client,
        member,
        path,
        printer,
        printing,
        db_session,
        make_failure_detector,
        make_failure_settings,
        make_failure_watch,
    ) -> None:
        make_failure_detector()
        make_failure_settings(printer)
        make_failure_watch(printing, watched_s=600)
        printing.state = PrintJobState.PAUSED
        db_session.commit()

        response = client.get(path, headers=member(PrinterRole.VIEW))

        assert response.json()["status"] == "paused"

    def test_names_the_photo_to_someone_with_camera_access(
        self,
        client,
        make_user,
        headers_for,
        grant_printer_role,
        grant_camera_role,
        path,
        printer,
        printing,
        make_print_photo,
        make_failure_alert,
    ) -> None:
        user = make_user()
        grant_printer_role(user, printer, PrinterRole.VIEW)
        grant_camera_role(user, printer)
        photo = make_print_photo(printing, kind=PrintPhotoKind.ALERT)
        alert = make_failure_alert(printing, photo_id=photo.id)

        shown = client.get(path, headers=headers_for(user)).json()["alert"]

        assert (shown["id"], shown["photo_id"]) == (alert.id, photo.id)

    def test_hides_the_photo_from_someone_without_camera_access(
        self,
        client,
        member,
        path,
        printing,
        make_print_photo,
        make_failure_alert,
    ) -> None:
        photo = make_print_photo(printing, kind=PrintPhotoKind.ALERT)
        alert = make_failure_alert(printing, photo_id=photo.id)

        shown = client.get(path, headers=member(PrinterRole.ADMIN)).json()["alert"]

        assert (shown["id"], shown["photo_id"]) == (alert.id, None)

    def test_an_alert_goes_with_its_print(
        self, client, member, path, printing, db_session, make_failure_alert
    ) -> None:
        make_failure_alert(printing)
        printing.state = PrintJobState.COMPLETED
        db_session.commit()

        response = client.get(path, headers=member(PrinterRole.VIEW))

        assert response.json()["alert"] is None

    def test_refuses_someone_who_cannot_see_the_printer(
        self, client, user_headers, path, printing, make_failure_alert
    ) -> None:
        make_failure_alert(printing)

        assert client.get(path, headers=user_headers()).status_code in {403, 404}


class TestConfigureFailureAlerts:
    def test_a_printer_admin_turns_them_on(
        self, client, member, path, printer, db_session
    ) -> None:
        response = client.put(
            path,
            json={"enabled": True, "sensitivity": "high"},
            headers=member(PrinterRole.ADMIN),
        )

        assert response.status_code == 200, response.text
        saved = db_session.get(PrinterFailureSettings, printer.id)
        assert (saved.enabled, saved.sensitivity) == (True, FailureSensitivity.HIGH)

    @pytest.mark.parametrize("role", [PrinterRole.VIEW, PrinterRole.CONTROL])
    def test_refuses_someone_who_does_not_manage_the_printer(
        self, client, member, path, printer, db_session, role
    ) -> None:
        response = client.put(
            path, json={"enabled": True, "sensitivity": "high"}, headers=member(role)
        )

        assert response.status_code == 403, response.text
        assert db_session.get(PrinterFailureSettings, printer.id) is None

    def test_refuses_an_unknown_sensitivity(self, client, member, path) -> None:
        response = client.put(
            path,
            json={"enabled": True, "sensitivity": "extreme"},
            headers=member(PrinterRole.ADMIN),
        )

        assert response.status_code == 422


class TestDismissFailureAlert:
    @pytest.fixture
    def watch(self, printer, printing, make_failure_settings, make_failure_watch):
        make_failure_settings(printer)
        return make_failure_watch(printing, watched_s=600, recent=0.6, baseline=0.1)

    @pytest.fixture
    def alert(self, printing, watch, make_failure_alert) -> PrintFailureAlert:
        return make_failure_alert(printing)

    @pytest.fixture
    def dismiss(self, client, path, alert) -> Callable:
        return lambda headers: client.post(
            f"{path}/{alert.id}/dismiss", headers=headers
        )

    def test_closes_the_alert(self, dismiss, member, alert, db_session) -> None:
        response = dismiss(member(PrinterRole.CONTROL))

        db_session.expire_all()
        assert response.json()["alert"] is None, response.text
        assert db_session.get(PrintFailureAlert, alert.id).state is (
            FailureAlertState.DISMISSED
        )

    def test_asks_for_more_evidence_during_the_rest_of_the_print(
        self, dismiss, member, printing, db_session
    ) -> None:
        dismiss(member(PrinterRole.CONTROL))

        db_session.expire_all()
        watch = db_session.get(PrintFailureWatch, printing.id)
        assert (watch.dismissals, watch.baseline) == (1, 0.6)

    def test_dismissing_twice_counts_once(
        self, dismiss, member, printing, db_session
    ) -> None:
        headers = member(PrinterRole.CONTROL)
        dismiss(headers)

        response = dismiss(headers)

        db_session.expire_all()
        assert response.status_code == 200, response.text
        assert db_session.get(PrintFailureWatch, printing.id).dismissals == 1

    @pytest.mark.parametrize("role", [PrinterRole.VIEW, PrinterRole.PRINT])
    def test_refuses_someone_who_cannot_control_the_printer(
        self, dismiss, member, alert, db_session, role
    ) -> None:
        response = dismiss(member(role))

        db_session.expire_all()
        assert response.status_code == 403, response.text
        assert db_session.get(PrintFailureAlert, alert.id).state is (
            FailureAlertState.OPEN
        )

    def test_refuses_a_read_only_key(self, dismiss, member) -> None:
        response = dismiss(member(PrinterRole.CONTROL, scope="read"))

        assert response.status_code == 401, response.text

    def test_does_not_find_the_alert_of_another_printer(
        self,
        client,
        alert,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
    ) -> None:
        own = make_printer()
        user = make_user()
        grant_printer_role(user, own, PrinterRole.CONTROL)

        response = client.post(
            f"/api/v1/printers/{own.id}/failure-alerts/{alert.id}/dismiss",
            headers=headers_for(user),
        )

        db_session.expire_all()
        assert response.status_code == 404, response.text
        assert db_session.get(PrintFailureAlert, alert.id).state is (
            FailureAlertState.OPEN
        )
