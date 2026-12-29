"""The model comes from Obico's GitHub release, whole and unchanged, or not at all.

When this goes red PrintStash runs a file nobody checked, downloads from an
address nobody approved, or leaves hundreds of megabytes behind.
"""

import errno
from collections.abc import Callable
from dataclasses import replace

import pytest

from app.db.session import get_session_factory
from app.modules.printing.failure_alerts.model import installation, release
from app.modules.printing.failure_alerts.model.installation import (
    InstallCancelled,
    InstallError,
)
from app.schemas.failure_alerts import ModelInstallProblem
from tests.fakes.failure_model import FailureModelHost
from tests.fixtures.failure_model import failure_model as _failure_model  # noqa: F401


def install(
    *,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int], None] = lambda _count: None,
) -> None:
    installation.install(get_session_factory(), cancelled=cancelled, progress=progress)


def left_behind(host: FailureModelHost) -> list[str]:
    folder = host.release.path.parent
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


@pytest.mark.usefixtures("db_session")
class TestInstall:
    def test_downloads_the_file_through_githubs_redirect(self, failure_model) -> None:
        received: list[int] = []

        install(progress=received.append)

        assert failure_model.release.path.read_bytes() == failure_model.original
        assert sum(received) == failure_model.release.size
        assert failure_model.asked == [
            "github.com",
            "release-assets.githubusercontent.com",
        ]

    def test_uses_a_file_placed_by_hand(self, failure_model) -> None:
        failure_model.place()

        install()

        assert failure_model.asked == []

    def test_replaces_a_file_that_is_not_the_model(self, failure_model) -> None:
        failure_model.place(b"x" * failure_model.release.size)

        install()

        assert failure_model.release.path.read_bytes() == failure_model.original

    def test_clears_what_an_interrupted_download_left(self, failure_model) -> None:
        folder = failure_model.release.path.parent
        folder.mkdir(parents=True)
        (folder / "earlier.part").write_bytes(b"half")

        install()

        assert left_behind(failure_model) == ["tiny.onnx"]

    @pytest.mark.parametrize(
        ("change", "problem"),
        [
            pytest.param(
                {"content": b"x" * 40}, ModelInstallProblem.WRONG_FILE, id="other-file"
            ),
            pytest.param(
                {"cut_after": 100}, ModelInstallProblem.DOWNLOAD_FAILED, id="cut-off"
            ),
            pytest.param(
                {"offline": True}, ModelInstallProblem.DOWNLOAD_FAILED, id="offline"
            ),
            pytest.param(
                {"asset_url": "https://elsewhere.example/tiny.onnx"},
                ModelInstallProblem.DOWNLOAD_FAILED,
                id="sent-elsewhere",
            ),
        ],
    )
    def test_a_download_that_goes_wrong_leaves_nothing(
        self, failure_model, change, problem
    ) -> None:
        for name, value in change.items():
            setattr(failure_model, name, value)

        with pytest.raises(InstallError) as raised:
            install()

        assert raised.value.problem is problem
        assert left_behind(failure_model) == []
        assert "elsewhere.example" not in failure_model.asked

    def test_refuses_a_changed_file_of_the_right_size(self, failure_model) -> None:
        failure_model.content = (
            bytes([failure_model.content[0] ^ 1]) + (failure_model.content[1:])
        )

        with pytest.raises(InstallError) as raised:
            install()

        assert raised.value.problem is ModelInstallProblem.WRONG_FILE

    def test_a_disk_without_room_is_said_before_downloading(
        self, failure_model, monkeypatch
    ) -> None:
        huge = replace(failure_model.release, size=1 << 60)
        monkeypatch.setattr(release, "RELEASE", huge)

        with pytest.raises(InstallError) as raised:
            install()

        assert raised.value.problem is ModelInstallProblem.NO_SPACE
        assert failure_model.asked == []

    def test_a_disk_that_fills_up_is_said(self, failure_model) -> None:
        def full() -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        failure_model.before_reply = full

        with pytest.raises(InstallError) as raised:
            install()

        assert raised.value.problem is ModelInstallProblem.NO_SPACE

    def test_a_cancelled_download_leaves_nothing(self, failure_model) -> None:
        stopped = [False]
        failure_model.before_reply = lambda: stopped.append(True)

        with pytest.raises(InstallCancelled):
            install(cancelled=lambda: stopped[-1])

        assert left_behind(failure_model) == []


class TestRemove:
    def test_deletes_the_file(self, failure_model) -> None:
        failure_model.place()

        installation.remove()

        assert left_behind(failure_model) == []

    def test_does_nothing_without_one(self, failure_model) -> None:
        installation.remove()

        assert left_behind(failure_model) == []
