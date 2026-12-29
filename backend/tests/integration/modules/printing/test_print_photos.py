"""A camera photo is kept once, with proof of its bytes, or leaves nothing behind."""

import hashlib

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.core.time import ensure_utc
from app.db.models import (
    OwnedStorageObject,
    PrintPhoto,
    PrintPhotoKind,
    PrintPhotoType,
    StorageObjectState,
)
from app.modules.printing import print_photos
from app.modules.printing.camera_media.frames import image_frame
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import jpeg_bytes


@pytest.fixture
def attempt(make_model, make_file, make_print_job):
    return make_print_job(make_file(make_model()))


def _photos(session: Session) -> list[PrintPhoto]:
    session.expire_all()
    return list(session.exec(select(PrintPhoto).order_by(PrintPhoto.id)))


class TestStorePrintPhoto:
    def test_keeps_the_image_with_its_measured_size(self, db_session, attempt) -> None:
        data = jpeg_bytes("teal", (320, 180))
        frame = image_frame(data)

        photo = print_photos.store_print_photo(attempt.id, PrintPhotoKind.FINISH, frame)

        assert (photo.job_id, photo.kind) == (attempt.id, PrintPhotoKind.FINISH)
        assert (photo.width, photo.height) == (320, 180)
        assert photo.size_bytes == len(data)
        assert ensure_utc(photo.captured_at) == frame.captured_at
        assert print_photos.read_photo(photo).data == data

    def test_records_the_proof_a_deletion_needs(self, db_session, attempt) -> None:
        data = jpeg_bytes()

        photo = print_photos.store_print_photo(
            attempt.id, PrintPhotoKind.FINISH, image_frame(data)
        )

        [owned] = db_session.exec(select(OwnedStorageObject)).all()
        assert owned.key == get_backend().print_photo_key(attempt.id, photo.filename)
        assert owned.object_kind == "print_photo"
        assert owned.state == StorageObjectState.COMMITTED
        assert owned.sha256 == hashlib.sha256(data).hexdigest()

    def test_keeps_a_png_as_png(self, attempt) -> None:
        photo = print_photos.store_print_photo(
            attempt.id, PrintPhotoKind.FINISH, image_frame(jpeg_bytes(image="PNG"))
        )

        assert photo.content_type is PrintPhotoType.PNG
        assert photo.filename.endswith(".png")

    def test_keeps_the_first_finish_photo_of_an_attempt(
        self, db_session, attempt
    ) -> None:
        first = print_photos.store_print_photo(
            attempt.id, PrintPhotoKind.FINISH, image_frame(jpeg_bytes("red"))
        )

        again = print_photos.store_print_photo(
            attempt.id, PrintPhotoKind.FINISH, image_frame(jpeg_bytes("blue"))
        )

        assert again.id == first.id
        assert len(_photos(db_session)) == 1

    def test_keeps_every_alert_photo(self, db_session, attempt) -> None:
        for color in ("red", "blue"):
            print_photos.store_print_photo(
                attempt.id, PrintPhotoKind.ALERT, image_frame(jpeg_bytes(color))
            )

        assert len(_photos(db_session)) == 2

    def test_a_lost_race_returns_the_kept_photo(
        self, db_session, attempt, make_print_photo, monkeypatch
    ) -> None:
        kept = make_print_photo(attempt)
        lookup = print_photos._finish_photo
        answers = iter([lambda *_: None, lookup])
        monkeypatch.setattr(
            print_photos, "_finish_photo", lambda *args: next(answers)(*args)
        )

        photo = print_photos.store_print_photo(
            attempt.id, PrintPhotoKind.FINISH, image_frame(jpeg_bytes())
        )

        assert photo.id == kept.id
        db_session.expire_all()
        states = db_session.exec(select(OwnedStorageObject.state)).all()
        assert StorageObjectState.COMMITTED not in states

    def test_refuses_an_attempt_that_is_gone(self, db_session) -> None:
        with pytest.raises(OperationError, match="print_job_not_found"):
            print_photos.store_print_photo(
                999_999, PrintPhotoKind.FINISH, image_frame(jpeg_bytes())
            )

        assert db_session.exec(select(OwnedStorageObject)).all() == []

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b"\xff\xd8\xffcamera\xff\xd9", id="unreadable"),
            pytest.param(jpeg_bytes(size=(6000, 5000)), id="too-many-pixels"),
        ],
    )
    def test_refuses_an_image_it_cannot_measure(
        self, db_session, attempt, data
    ) -> None:
        with pytest.raises(CameraUnavailable, match="camera_invalid_image"):
            print_photos.store_print_photo(
                attempt.id, PrintPhotoKind.FINISH, image_frame(data)
            )

        assert _photos(db_session) == []

    def test_a_failed_commit_leaves_no_committed_bytes(
        self, db_session, attempt, monkeypatch
    ) -> None:
        def refuse(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("ledger offline")

        monkeypatch.setattr(print_photos, "adopt_publication", refuse)

        with pytest.raises(RuntimeError, match="ledger offline"):
            print_photos.store_print_photo(
                attempt.id, PrintPhotoKind.FINISH, image_frame(jpeg_bytes())
            )

        assert _photos(db_session) == []
        states = db_session.exec(select(OwnedStorageObject.state)).all()
        assert StorageObjectState.COMMITTED not in states


class TestFinishPhotoConstraint:
    def test_the_database_holds_one_finish_photo_per_attempt(
        self, db_session, attempt, make_print_photo
    ) -> None:
        make_print_photo(attempt)

        with pytest.raises(IntegrityError):
            make_print_photo(attempt)
