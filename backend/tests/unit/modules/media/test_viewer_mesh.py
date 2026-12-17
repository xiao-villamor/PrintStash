"""The uniform colour the compact viewer mesh carries over from its STL.

A converted 3MF writes its colour into the binary STL header; anything else,
including text that merely starts with the same words, carries no colour.
"""

from __future__ import annotations

import struct

import pytest

from app.modules.media.three_mf_viewer_color import STL_COLOR_PREFIX
from app.modules.media.viewer_mesh import embedded_color

TRIANGLE = struct.pack("<12fH", *([0.0] * 12), 0)


def binary_stl(header: bytes, triangles: int, *, extra: bytes = b"") -> bytes:
    return (
        header.ljust(80, b"\0")
        + struct.pack("<I", triangles)
        + TRIANGLE * triangles
        + extra
    )


class TestEmbeddedColor:
    def test_reads_the_colour_a_converted_project_wrote(self, tmp_path):
        path = tmp_path / "mesh.stl"
        path.write_bytes(binary_stl(STL_COLOR_PREFIX + b"\xe5\x30\x42", 2))

        assert embedded_color(path) == (0xE5, 0x30, 0x42)

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(binary_stl(b"plain binary", 1), id="other header"),
            pytest.param(
                binary_stl(STL_COLOR_PREFIX + b"\x01\x02\x03", 1, extra=b"x"),
                id="size disagrees with the triangle count",
            ),
            pytest.param(
                STL_COLOR_PREFIX + b"\x01\x02\x03", id="shorter than a header"
            ),
            pytest.param(b"", id="empty"),
        ],
    )
    def test_carries_no_colour_otherwise(self, tmp_path, payload):
        path = tmp_path / "mesh.stl"
        path.write_bytes(payload)

        assert embedded_color(path) is None
