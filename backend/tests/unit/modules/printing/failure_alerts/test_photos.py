"""A photo leaves PrintStash through an address that works once, briefly.

The detector has no account, so the address is all that protects a picture of
someone's workshop. When this goes red a leaked address shows more than the one
photo it was made for, or keeps showing it.
"""

import os
import stat
import time
from pathlib import Path

import pytest

from app.core.config import _overlay
from app.modules.printing.failure_alerts import photos
from app.modules.printing.failure_alerts.photos import DetectorPhoto

PHOTO = DetectorPhoto(b"a frame", "image/jpeg")


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
    return tmp_path / "_failure_photos"


def age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


class TestPublish:
    def test_each_photo_gets_an_unguessable_address(self, folder: Path) -> None:
        first, second = photos.publish(PHOTO), photos.publish(PHOTO)

        assert first != second
        assert min(len(first), len(second)) >= 43

    def test_the_file_name_does_not_reveal_the_address(self, folder: Path) -> None:
        token = photos.publish(PHOTO)

        assert [token in path.name for path in folder.iterdir()] == [False]

    def test_only_the_server_account_can_read_the_file(self, folder: Path) -> None:
        photos.publish(PHOTO)

        modes = [stat.S_IMODE(path.stat().st_mode) for path in folder.iterdir()]
        assert modes == [0o600]

    def test_a_photo_nobody_took_is_removed_by_the_next(self, folder: Path) -> None:
        photos.publish(PHOTO)
        (abandoned,) = folder.iterdir()
        age(abandoned, photos.PHOTO_SECONDS + 1)

        photos.publish(PHOTO)

        assert not abandoned.exists()


class TestTake:
    @pytest.mark.parametrize("media_type", ["image/jpeg", "image/png"])
    def test_returns_the_photo(self, folder: Path, media_type: str) -> None:
        photo = DetectorPhoto(b"a frame", media_type)

        assert photos.take(photos.publish(photo)) == photo

    def test_the_second_attempt_finds_nothing(self, folder: Path) -> None:
        token = photos.publish(PHOTO)
        photos.take(token)

        assert photos.take(token) is None

    def test_an_expired_photo_is_gone(self, folder: Path) -> None:
        token = photos.publish(PHOTO)
        (path,) = folder.iterdir()
        age(path, photos.PHOTO_SECONDS + 1)

        assert photos.take(token) is None

    @pytest.mark.parametrize(
        "token",
        [
            pytest.param("unknown", id="unknown"),
            pytest.param("", id="empty"),
            pytest.param("../../etc/passwd", id="path"),
            pytest.param("\x00", id="null-byte"),
        ],
    )
    def test_a_made_up_token_finds_nothing(self, folder: Path, token: str) -> None:
        photos.publish(PHOTO)

        assert photos.take(token) is None


class TestWithdraw:
    def test_a_withdrawn_photo_cannot_be_taken(self, folder: Path) -> None:
        token = photos.publish(PHOTO)

        assert photos.withdraw(token)
        assert photos.take(token) is None

    def test_reports_a_photo_that_was_already_taken(self, folder: Path) -> None:
        token = photos.publish(PHOTO)
        photos.take(token)

        assert not photos.withdraw(token)
