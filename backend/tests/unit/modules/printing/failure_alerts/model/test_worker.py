"""A photo becomes one number per failure, the same ones Obico's server gives.

The model was trained behind a particular way of shrinking a photo and of
joining neighbouring boxes. Any other way moves its answers: weak evidence
turns into an alert, or a failing print goes unnoticed.
"""

import json
import os
import struct
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.modules.printing.failure_alerts.model import worker
from app.modules.printing.failure_alerts.model.worker import (
    LoadedModel,
    distinct_confidences,
    serve,
)
from tests.fakes.failure_model import RED, jpeg_of, model_bytes

LEFT = [0.1, 0.1, 0.5, 0.5]
ALMOST_LEFT = [0.1, 0.1, 0.5, 0.52]
MOSTLY_LEFT = [0.1, 0.1, 0.5, 0.288]
HALF_LEFT = [0.1, 0.1, 0.5, 0.272]
RIGHT = [0.6, 0.6, 0.9, 0.9]
POINT = [0.2, 0.2, 0.2, 0.2]


def distinct(*seen: tuple[list[float], float]) -> list[float]:
    boxes = np.array([box for box, _ in seen], dtype=np.float32).reshape(-1, 4)
    sure = np.array([confidence for _, confidence in seen], dtype=np.float32)
    return [round(value, 2) for value in distinct_confidences(boxes, sure)]


class TestDistinctConfidences:
    @pytest.mark.parametrize(
        ("seen", "expected"),
        [
            pytest.param([], [], id="nothing"),
            pytest.param([(LEFT, 0.079)], [], id="too-unsure"),
            pytest.param([(LEFT, 0.08)], [0.08], id="just-sure-enough"),
            pytest.param([(ALMOST_LEFT, 0.6), (LEFT, 0.8)], [0.8], id="same-failure"),
            pytest.param(
                [(LEFT, 0.8), (MOSTLY_LEFT, 0.6)], [0.8], id="overlap-of-47-percent"
            ),
            pytest.param(
                [(LEFT, 0.8), (HALF_LEFT, 0.6)], [0.8, 0.6], id="overlap-of-43-percent"
            ),
            pytest.param([(LEFT, 0.5), (RIGHT, 0.7)], [0.7, 0.5], id="two-failures"),
            pytest.param([(POINT, 0.4)], [0.4], id="empty-box"),
            pytest.param([(LEFT, 1.0000001)], [1.0], id="rounded-above-one"),
        ],
    )
    def test_counts_each_failure_once(self, seen, expected) -> None:
        assert distinct(*seen) == expected


@pytest.fixture
def model(tmp_path: Path) -> LoadedModel:
    path = tmp_path / "tiny.onnx"
    path.write_bytes(model_bytes())
    return LoadedModel(path)


class TestDetect:
    def test_shrinks_a_photo_by_sampling_it(self, model) -> None:
        columns = np.zeros((128, 128, 3), dtype=np.uint8)
        columns[:, 1::4, 0] = columns[:, 2::4, 0] = 255

        sure = model.detect(Image.fromarray(columns))

        assert sure == pytest.approx([1.0], abs=0.01)

    @pytest.mark.parametrize(
        "size", [(16, 12), (32, 32), (640, 480), (720, 1280)], ids=str
    )
    def test_fills_the_input_whatever_the_size_of_the_photo(self, model, size) -> None:
        sure = model.detect(Image.new("RGB", size, (255, 0, 0)))

        assert sure == pytest.approx([1.0], abs=0.01)


class TestServe:
    def test_answers_each_photo_in_turn(self, model) -> None:
        reading, writing = os.pipe()
        for photo in (b"not a photo", jpeg_of(RED)):
            os.write(writing, struct.pack("!I", len(photo)) + photo)
        os.close(writing)
        answers = BytesIO()

        with os.fdopen(reading, "rb", buffering=0) as source:
            serve(source, answers, model)

        unreadable, seen = map(json.loads, answers.getvalue().splitlines())
        assert unreadable == {"unreadable": True}
        assert seen == {"confidences": [pytest.approx(1.0, abs=0.02)]}

    def test_leaves_when_no_photo_arrives(self, model, monkeypatch) -> None:
        monkeypatch.setattr(worker, "IDLE_SECONDS", 0.05)
        reading, writing = os.pipe()
        with os.fdopen(reading, "rb", buffering=0) as source, os.fdopen(writing, "wb"):
            assert serve(source, open(os.devnull, "wb"), model) is None

    def test_leaves_when_printstash_stops_in_the_middle_of_a_photo(self, model) -> None:
        reading, writing = os.pipe()
        os.write(writing, struct.pack("!I", 100) + b"half")
        os.close(writing)

        with os.fdopen(reading, "rb", buffering=0) as source:
            assert serve(source, open(os.devnull, "wb"), model) is None
