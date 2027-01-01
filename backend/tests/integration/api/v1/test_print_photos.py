"""Photos of a print answer only to people who may see that printer's camera."""

import io
from datetime import datetime, timedelta

import pytest
from PIL import Image
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import PrinterRole, PrintJobState, PrintPhotoKind, User
from app.db.models.cameras import CameraRole
from app.db.models.failure_alerts import FailureAlertState
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_stored_print_photo, jpeg_bytes


def _photos_url(printer, job) -> str:
    return f"/api/v1/printers/{printer.id}/jobs/{job.id}/photos"


@pytest.fixture
def printer(make_printer):
    return make_printer("Photographed")


@pytest.fixture
def job(printer, make_model, make_file, make_print_job):
    return make_print_job(make_file(make_model()), printer=printer)


@pytest.fixture
def photo(db_session, job):
    return build_stored_print_photo(db_session, get_backend(), job)


@pytest.fixture
def viewer(printer, make_user, grant_camera_role, headers_for):
    user = make_user("photo-viewer")
    grant_camera_role(user, printer, CameraRole.VIEW)
    return headers_for(user)


class TestListPrintPhotos:
    def test_describes_each_photo_oldest_first(
        self, client, viewer, printer, job, photo, make_print_photo
    ) -> None:
        earlier = make_print_photo(
            job,
            kind=PrintPhotoKind.ALERT,
            captured_at=photo.captured_at.replace(year=2020),
        )

        listed = client.get(_photos_url(printer, job), headers=viewer)

        assert listed.status_code == 200, listed.text
        assert [row["id"] for row in listed.json()] == [earlier.id, photo.id]
        described = listed.json()[1]
        assert described.pop("captured_at").endswith("Z")
        assert described == {
            "id": photo.id,
            "kind": "finish",
            "content_type": "image/jpeg",
            "size_bytes": len(jpeg_bytes()),
            "width": 640,
            "height": 360,
            "alert": None,
        }

    @pytest.mark.parametrize(
        ("state", "closed"),
        [
            (FailureAlertState.OPEN, False),
            (FailureAlertState.DISMISSED, True),
            (FailureAlertState.ENDED, True),
        ],
    )
    def test_dates_the_failure_alert_a_photo_belongs_to(
        self,
        client,
        viewer,
        printer,
        job,
        make_print_photo,
        make_failure_alert,
        state,
        closed,
    ) -> None:
        raised = datetime(2026, 12, 30, 7, 40, 3)
        answered = datetime(2026, 12, 30, 7, 43, 10) if closed else None
        suspected = make_print_photo(job, kind=PrintPhotoKind.ALERT)
        make_failure_alert(
            job,
            photo_id=suspected.id,
            raised_at=raised,
            state=state,
            closed_at=answered,
        )

        (listed,) = client.get(_photos_url(printer, job), headers=viewer).json()

        assert listed["alert"] == {
            "raised_at": "2026-12-30T07:40:03Z",
            "state": state.value,
            "closed_at": "2026-12-30T07:43:10Z" if closed else None,
        }

    def test_lists_nothing_for_a_print_without_photos(
        self, client, viewer, printer, job
    ) -> None:
        listed = client.get(_photos_url(printer, job), headers=viewer)

        assert listed.json() == []


class TestReadPrintPhoto:
    def test_serves_the_original_privately(
        self, client, viewer, printer, job, photo
    ) -> None:
        read = client.get(f"{_photos_url(printer, job)}/{photo.id}", headers=viewer)

        assert read.status_code == 200, read.text
        assert read.content == jpeg_bytes()
        assert read.headers["content-type"] == "image/jpeg"
        assert read.headers["cache-control"] == "private, no-cache"
        assert read.headers["x-content-type-options"] == "nosniff"

    def test_serves_a_smaller_thumbnail(
        self, client, viewer, printer, job, db_session
    ) -> None:
        large = build_stored_print_photo(
            db_session, get_backend(), job, data=jpeg_bytes(size=(1920, 1080))
        )

        read = client.get(
            f"{_photos_url(printer, job)}/{large.id}?size=thumbnail", headers=viewer
        )

        assert read.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(read.content)) as image:
            assert image.width < 1920

    def test_answers_a_known_photo_without_its_bytes(
        self, client, viewer, printer, job, photo
    ) -> None:
        url = f"{_photos_url(printer, job)}/{photo.id}"
        etag = client.get(url, headers=viewer).headers["etag"]

        again = client.get(url, headers={**viewer, "If-None-Match": etag})

        assert again.status_code == 304
        assert again.content == b""

    def test_reports_a_photo_whose_bytes_are_missing(
        self, client, viewer, printer, job, make_print_photo
    ) -> None:
        lost = make_print_photo(job)

        read = client.get(f"{_photos_url(printer, job)}/{lost.id}", headers=viewer)

        assert read.status_code == 410
        assert read.json()["detail"] == "print_photo_blob_missing"


class TestPhotoAccess:
    @pytest.mark.parametrize("suffix", ["", "/{photo}"], ids=["list", "read"])
    def test_a_printer_role_does_not_open_the_photos(
        self,
        client,
        make_user,
        grant_printer_role,
        headers_for,
        printer,
        job,
        photo,
        suffix,
    ) -> None:
        operator = make_user("printer-admin-only")
        grant_printer_role(operator, printer, PrinterRole.ADMIN)

        refused = client.get(
            _photos_url(printer, job) + suffix.format(photo=photo.id),
            headers=headers_for(operator),
        )

        assert refused.status_code == 403

    @pytest.mark.parametrize("suffix", ["", "/{photo}"], ids=["list", "read"])
    def test_a_camera_grant_elsewhere_does_not_open_the_photos(
        self,
        client,
        viewer,
        make_printer,
        make_print_job,
        make_file,
        make_model,
        suffix,
        db_session,
    ) -> None:
        other = make_printer("Private")
        hidden = make_print_job(make_file(make_model()), printer=other)
        image = build_stored_print_photo(db_session, get_backend(), hidden)

        refused = client.get(
            _photos_url(other, hidden) + suffix.format(photo=image.id), headers=viewer
        )

        assert refused.status_code == 403

    @pytest.mark.parametrize("suffix", ["", "/{photo}"], ids=["list", "read"])
    def test_a_job_is_only_found_under_its_own_printer(
        self,
        client,
        viewer,
        printer,
        make_printer,
        make_print_job,
        make_file,
        make_model,
        db_session,
        suffix,
    ) -> None:
        elsewhere = make_print_job(make_file(make_model()), printer=make_printer())
        image = build_stored_print_photo(db_session, get_backend(), elsewhere)

        missing = client.get(
            _photos_url(printer, elsewhere) + suffix.format(photo=image.id),
            headers=viewer,
        )

        assert missing.status_code == 404
        assert missing.json()["detail"] == "print_job_not_found"

    def test_a_photo_is_only_found_under_its_own_job(
        self, client, viewer, printer, job, photo, make_print_job, make_file, make_model
    ) -> None:
        sibling = make_print_job(make_file(make_model()), printer=printer)

        missing = client.get(
            f"{_photos_url(printer, sibling)}/{photo.id}", headers=viewer
        )

        assert missing.status_code == 404
        assert missing.json()["detail"] == "print_photo_not_found"

    def test_an_anonymous_reader_is_refused(self, client, printer, job, photo) -> None:
        assert client.get(f"{_photos_url(printer, job)}/{photo.id}").status_code == 401


class TestHistoryPhotos:
    def test_the_printer_jobs_name_their_finish_photo(
        self, client, viewer, printer, job, photo, grant_printer_role, db_session
    ) -> None:
        reader = db_session.exec(
            select(User).where(User.username == "photo-viewer")
        ).one()
        grant_printer_role(reader, printer, PrinterRole.VIEW)

        listed = client.get(f"/api/v1/printers/{printer.id}/jobs", headers=viewer)

        assert [row["finish_photo_id"] for row in listed.json()] == [photo.id]

    def test_the_printer_jobs_hide_photos_without_a_camera_grant(
        self, client, printer, job, photo, make_user, grant_printer_role, headers_for
    ) -> None:
        operator = make_user("printer-only")
        grant_printer_role(operator, printer, PrinterRole.ADMIN)

        listed = client.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=headers_for(operator)
        )

        assert [row["finish_photo_id"] for row in listed.json()] == [None]

    def test_the_model_history_names_the_finish_photo(
        self, client, auth_headers, job, photo, make_print_photo
    ) -> None:
        make_print_photo(job, kind=PrintPhotoKind.ALERT)

        listed = client.get(
            f"/api/v1/models/{job.model_id}/print-jobs", headers=auth_headers
        )

        assert [row["finish_photo_id"] for row in listed.json()] == [photo.id]

    def test_the_printer_statistics_name_the_finish_photo(
        self, client, auth_headers, db_session, printer, job, photo
    ) -> None:
        job.state = PrintJobState.COMPLETED
        job.started_at = job.finished_at = utcnow()
        db_session.add(job)
        db_session.commit()

        listed = client.get(
            f"/api/v1/models/stats/prints/printers/{printer.id}/jobs",
            params={"end_at": (utcnow() + timedelta(minutes=1)).isoformat()},
            headers=auth_headers,
        )

        assert listed.status_code == 200, listed.text
        assert [row["finish_photo_id"] for row in listed.json()["items"]] == [photo.id]


class TestFinishPhotoSetting:
    @pytest.mark.parametrize(
        ("role", "status"), [(CameraRole.MANAGE, 204), (CameraRole.VIEW, 403)]
    )
    def test_needs_the_camera_manage_grant(
        self, client, printer, make_user, grant_camera_role, headers_for, role, status
    ) -> None:
        user = make_user("setting-writer")
        grant_camera_role(user, printer, role)

        written = client.put(
            f"/api/v1/printers/{printer.id}/cameras/finish-photo",
            headers=headers_for(user),
            json={"enabled": False},
        )

        assert written.status_code == status
