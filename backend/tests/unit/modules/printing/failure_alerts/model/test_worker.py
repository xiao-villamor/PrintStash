"""What the model answers becomes one number per failure it saw.

Neighbouring boxes describe the same mess. Counted separately they turn weak
evidence into an alert, and dropped together a failing print goes unnoticed.
"""

import os
import struct
from pathlib import Path

import numpy as np
import pytest

from app.modules.printing.failure_alerts.model import worker
from app.modules.printing.failure_alerts.model.worker import (
    LoadedModel,
    distinct_confidences,
    serve,
)
from tests.fakes.failure_model import model_bytes

LEFT = [0.1, 0.1, 0.5, 0.5]
ALMOST_LEFT = [0.1, 0.1, 0.5, 0.52]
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
            pytest.param([(LEFT, 0.09)], [], id="too-unsure"),
            pytest.param([(LEFT, 0.1)], [0.1], id="just-sure-enough"),
            pytest.param([(ALMOST_LEFT, 0.6), (LEFT, 0.8)], [0.8], id="same-failure"),
            pytest.param([(LEFT, 0.5), (RIGHT, 0.7)], [0.7, 0.5], id="two-failures"),
            pytest.param([(POINT, 0.4)], [0.4], id="empty-box"),
            pytest.param([(LEFT, 1.0000001)], [1.0], id="rounded-above-one"),
        ],
    )
    def test_counts_each_failure_once(self, seen, expected) -> None:
        assert distinct(*seen) == expected


class TestServe:
    @pytest.fixture
    def model(self, tmp_path: Path) -> LoadedModel:
        path = tmp_path / "tiny.onnx"
        path.write_bytes(model_bytes())
        return LoadedModel(path)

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
