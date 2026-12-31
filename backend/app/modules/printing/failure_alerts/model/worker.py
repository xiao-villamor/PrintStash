"""The child process that holds the model and looks at one photo at a time.

It speaks length-prefixed photos in and JSON lines out. It loads only what the
model needs, gives way to everything else on the machine, and leaves by itself
when no photo arrives for a while, which returns the model's memory.

This code is PrintStash's own, written from what the model declares: it takes
one RGB image with values from 0 to 1, and answers corner boxes and, for each
box, how sure it is that the box shows a failure. How a photo is shrunk and the
two limits below were measured against the answers of Obico's server: see
docs/adr/0038-failure-model.md before changing them.
"""

import json
import os
import select
import struct
import sys
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import numpy as np
from PIL import Image

from app.modules.inference.dedicated import open_session

IDLE_SECONDS = 60.0
HEADER = struct.Struct("!I")
MINIMUM_CONFIDENCE = 0.08
SAME_FAILURE_OVERLAP = 0.45


def _overlap(box: np.ndarray, others: np.ndarray) -> np.ndarray:
    low = np.maximum(box[:2], others[:, :2])
    high = np.minimum(box[2:], others[:, 2:])
    shared = np.clip(high - low, 0, None).prod(axis=1)
    areas = (others[:, 2:] - others[:, :2]).prod(axis=1)
    total = (box[2:] - box[:2]).prod() + areas - shared
    return shared / np.maximum(total, np.finfo(np.float32).tiny)


def distinct_confidences(boxes: np.ndarray, confidences: np.ndarray) -> list[float]:
    """Each failure once, by its surest box: neighbours describe the same one."""
    likely = confidences >= MINIMUM_CONFIDENCE
    boxes, confidences = boxes[likely], confidences[likely]
    found: list[float] = []
    while confidences.size:
        surest = int(confidences.argmax())
        found.append(min(1.0, float(confidences[surest])))
        separate = _overlap(boxes[surest], boxes) < SAME_FAILURE_OVERLAP
        separate[surest] = False
        boxes, confidences = boxes[separate], confidences[separate]
    return found


class LoadedModel:
    def __init__(self, path: Path) -> None:
        self._session = open_session(path)
        entry = self._session.get_inputs()[0]
        self._input = entry.name
        _, _, self._height, self._width = entry.shape

    def detect(self, photo: Image.Image) -> list[float]:
        fitted = photo.convert("RGB").transform(
            (self._width, self._height),
            Image.Transform.AFFINE,
            (photo.width / self._width, 0, 0, 0, photo.height / self._height, 0),
            resample=Image.Resampling.BILINEAR,
        )
        pixels = np.asarray(fitted, dtype=np.float32).transpose(2, 0, 1)[None] / 255
        boxes, confidences = self._session.run(None, {self._input: pixels})
        return distinct_confidences(
            np.asarray(boxes).reshape(-1, 4), np.asarray(confidences).reshape(-1)
        )


def _answer(model: LoadedModel, data: bytes) -> dict[str, object]:
    try:
        photo = Image.open(BytesIO(data))
        photo.load()
    except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
        return {"unreadable": True}
    return {"confidences": model.detect(photo)}


def _read(source: BinaryIO, size: int) -> bytes | None:
    data = bytearray()
    while len(data) < size:
        chunk = source.read(size - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


def serve(source: BinaryIO, answers: BinaryIO, model: LoadedModel) -> None:
    while select.select([source], [], [], IDLE_SECONDS)[0]:
        header = _read(source, HEADER.size)
        if header is None:
            return
        photo = _read(source, HEADER.unpack(header)[0])
        if photo is None:
            return
        answers.write(json.dumps(_answer(model, photo)).encode() + b"\n")


def main() -> None:
    os.nice(10)
    with (
        os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0) as answers,
        os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0) as photos,
    ):
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        serve(photos, answers, LoadedModel(Path(sys.argv[1])))


if __name__ == "__main__":
    main()
