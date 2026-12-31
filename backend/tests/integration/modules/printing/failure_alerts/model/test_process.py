"""The model runs in a process whose trouble is never PrintStash's.

Real processes with a tiny model. When this goes red a photo is judged wrongly,
a stuck model blocks every watched print, or its memory is never given back.
"""

import os
import signal
import subprocess

import pytest

from app.db.models.failure_alerts import DetectorProblem
from app.modules.printing.failure_alerts.detector import DetectorError, UnreadablePhoto
from app.modules.printing.failure_alerts.model import process as module
from app.modules.printing.failure_alerts.model.process import model_process
from tests.fakes.failure_model import BLACK, RED, jpeg_of
from tests.fixtures.failure_model import failure_model as _failure_model  # noqa: F401


@pytest.fixture
def child_ids(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The processes started by a test, in order."""
    started: list[int] = []
    spawn = module._spawn

    def counted(model):
        child = spawn(model)
        started.append(child.pid)
        return child

    monkeypatch.setattr(module, "_spawn", counted)
    return started


def running(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


class TestConfidences:
    def test_is_sure_of_a_failing_print(self, failure_model) -> None:
        failure_model.place()

        assert model_process.confidences(jpeg_of(RED)) == [pytest.approx(1.0, abs=0.02)]

    def test_sees_nothing_wrong_in_a_good_print(self, failure_model) -> None:
        failure_model.place()

        assert model_process.confidences(jpeg_of(BLACK)) == []

    def test_one_process_looks_at_every_photo(self, failure_model, child_ids) -> None:
        failure_model.place()

        for _ in range(3):
            model_process.confidences(jpeg_of(BLACK))

        assert len(child_ids) == 1

    def test_a_damaged_photo_does_not_cost_the_process(
        self, failure_model, child_ids
    ) -> None:
        failure_model.place()

        with pytest.raises(UnreadablePhoto):
            model_process.confidences(b"not a photo")

        assert model_process.confidences(jpeg_of(BLACK)) == []
        assert len(child_ids) == 1


class TestProblems:
    def test_says_the_file_is_gone(self, failure_model) -> None:
        with pytest.raises(DetectorError) as raised:
            model_process.confidences(jpeg_of(BLACK))

        assert raised.value.problem is DetectorProblem.MODEL_MISSING

    def test_says_a_broken_file_does_not_run(self, failure_model) -> None:
        failure_model.place(b"x" * failure_model.release.size)

        with pytest.raises(DetectorError) as raised:
            model_process.confidences(jpeg_of(BLACK))

        assert raised.value.problem is DetectorProblem.MODEL_FAILED

    def test_a_process_killed_for_memory_is_replaced(
        self, failure_model, child_ids, monkeypatch
    ) -> None:
        failure_model.place()
        spawn = module._spawn
        doomed = ["sh", "-c", "read _; kill -9 $$"]
        monkeypatch.setattr(
            module,
            "_spawn",
            lambda _model: subprocess.Popen(
                doomed,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                start_new_session=True,
            ),
        )

        with pytest.raises(DetectorError) as raised:
            model_process.confidences(b"\n")
        monkeypatch.setattr(module, "_spawn", spawn)

        assert raised.value.problem is DetectorProblem.OUT_OF_MEMORY
        assert model_process.confidences(jpeg_of(BLACK)) == []

    def test_a_process_that_hangs_is_stopped(
        self, failure_model, child_ids, monkeypatch
    ) -> None:
        failure_model.place()
        model_process.confidences(jpeg_of(BLACK))
        os.kill(child_ids[0], signal.SIGSTOP)
        monkeypatch.setattr(module, "ANSWER_TIMEOUT_S", 0.2)

        with pytest.raises(DetectorError) as raised:
            model_process.confidences(jpeg_of(BLACK))

        assert raised.value.problem is DetectorProblem.TIMEOUT
        assert not running(child_ids[0])

    def test_a_process_that_just_left_does_not_lose_the_photo(
        self, failure_model, monkeypatch
    ) -> None:
        failure_model.place()
        spawn = module._spawn
        leaving = iter([["sh", "-c", "sleep 0.2"]])

        def start(model):
            command = next(leaving, None)
            if command is None:
                return spawn(model)
            return subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                start_new_session=True,
            )

        monkeypatch.setattr(module, "_spawn", start)

        assert model_process.confidences(jpeg_of(RED)) == [pytest.approx(1.0, abs=0.02)]


class TestClose:
    def test_gives_the_memory_back(self, failure_model, child_ids) -> None:
        failure_model.place()
        model_process.confidences(jpeg_of(BLACK))

        model_process.close()

        assert not running(child_ids[0])

    def test_the_next_print_starts_it_again(self, failure_model, child_ids) -> None:
        failure_model.place()
        model_process.confidences(jpeg_of(BLACK))
        model_process.close()

        assert model_process.confidences(jpeg_of(BLACK)) == []
        assert len(child_ids) == 2
