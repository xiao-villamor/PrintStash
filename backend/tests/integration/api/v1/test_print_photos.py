"""Photos of a print answer only to people who may see that printer's camera."""

import io

import pytest
from PIL import Image

from app.db.models import PrinterRole, PrintPhotoKind
from app.db.models.cameras import CameraRole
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
