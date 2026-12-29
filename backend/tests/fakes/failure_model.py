"""A detection model small enough to build in a test, and GitHub serving it.

The model declares the same input and outputs as Obico's. It is sure of a
failure as far as the photo is red, sees the same one twice, and sees another
as far as the photo is green. The host follows GitHub's release downloads: the
public address redirects to a second one that holds the bytes.
"""

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

from app.modules.printing.failure_alerts.model.release import ModelRelease

RELEASE_URL = "https://github.com/example/models/releases/download/one/tiny.onnx"
ASSET_URL = "https://release-assets.githubusercontent.com/tiny.onnx?signature=secret"
RED, GREEN, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 0)


def jpeg_of(color: tuple[int, int, int]) -> bytes:
    content = BytesIO()
    Image.new("RGB", (64, 48), color).save(content, format="JPEG", quality=95)
    return content.getvalue()


def model_bytes() -> bytes:
    import numpy as np
    from onnx import TensorProto, helper, numpy_helper

    corners = np.array(
        [[0.1, 0.1, 0.5, 0.5], [0.1, 0.1, 0.5, 0.52], [0.6, 0.6, 0.9, 0.9]],
        dtype=np.float32,
    ).reshape(1, 3, 1, 4)
    by_channel = np.array([[1, 0.9, 0], [0, 0, 1], [0, 0, 0]], dtype=np.float32)
    graph = helper.make_graph(
        [
            helper.make_node(
                "ReduceMean", ["input"], ["mean"], axes=[2, 3], keepdims=0
            ),
            helper.make_node("MatMul", ["mean", "by_channel"], ["flat"]),
            helper.make_node("Reshape", ["flat", "shape"], ["confs"]),
            helper.make_node("Identity", ["corners"], ["boxes"]),
        ],
        "tiny",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, 32, 32])],
        [
            helper.make_tensor_value_info("boxes", TensorProto.FLOAT, [1, 3, 1, 4]),
            helper.make_tensor_value_info("confs", TensorProto.FLOAT, [1, 3, 1]),
        ],
        [
            numpy_helper.from_array(corners, "corners"),
            numpy_helper.from_array(by_channel, "by_channel"),
            numpy_helper.from_array(np.array([1, 3, 1]), "shape"),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 11)])
    model.ir_version = 6
    return model.SerializeToString()


class _Bytes(httpx.SyncByteStream):
    def __init__(self, data: bytes, cut_after: int | None) -> None:
        self._data = data
        self._cut_after = cut_after

    def __iter__(self) -> Iterator[bytes]:
        yield self._data[: self._cut_after]
        if self._cut_after is not None:
            raise httpx.ReadError("connection reset")


@dataclass
class FailureModelHost:
    """``content`` is what the second address serves instead of the model."""

    release: ModelRelease
    content: bytes
    cut_after: int | None = None
    asset_url: str = ASSET_URL
    offline: bool = False
    before_reply: Callable[[], None] | None = None
    asked: list[str] = field(default_factory=list)
    original: bytes = field(init=False)

    def __post_init__(self) -> None:
        self.original = self.content

    def reply(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.host)
        if self.offline:
            raise httpx.ConnectError("no route")
        if str(request.url) == RELEASE_URL:
            return httpx.Response(302, headers={"location": self.asset_url})
        if self.before_reply is not None:
            self.before_reply()
        return httpx.Response(200, stream=_Bytes(self.content, self.cut_after))

    def place(self, content: bytes | None = None) -> Path:
        """Put the file where an installation keeps it."""
        path = self.release.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.original if content is None else content)
        return path


def failure_model_host() -> FailureModelHost:
    content = model_bytes()
    release = ModelRelease(
        filename="tiny.onnx",
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        url=RELEASE_URL,
        page="https://github.com/TheSpaghettiDetective/obico-server/releases",
    )
    return FailureModelHost(release, content)
