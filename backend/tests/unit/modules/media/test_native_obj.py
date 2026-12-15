"""Native OBJ preview reading preserves the Python reader's results.

``TestReadPreview`` builds ``printstash_native`` from ``backend/rust`` and
compares the native reader with the Python reader on the same sources: equal
float64 positions and int64 indices in source order, or the same
``GeometryError`` code. Syntax the native reader declines and a module that
lacks the kernel must still produce the Python reader's result.
"""

from __future__ import annotations

import os
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from printstash_core.mesh.similarity import GeometryError

from app.core.config import _overlay
from app.modules.media import native_obj, native_render, visual_loading
from app.modules.media.native_obj import ObjReadLimits, read_preview
from app.modules.media.visual_loading import load_visual_mesh
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)

PART = (
    b"# exported part\nmtllib part.mtl\no part\n"
    b"v 0 0 0\nv 10 0 0\nv 10 10 0\nv 0 10 0\n"
    b"vn 0 0 1\nvt 0 0\nusemtl grey\ns off\n"
    b"f 1//1 2//1 3//1\nf 3/1/1 4/1/1 1/1/1\n"
)


def _load(path: Path, *, native: bool, monkeypatch) -> tuple | tuple[str, str]:
    """The loaded arrays, or the refusal's class and code."""
    with monkeypatch.context() as patch:
        if not native:
            patch.setattr(visual_loading, "read_preview", lambda source, limits: None)
        try:
            mesh = load_visual_mesh(path, ".obj")
        except GeometryError as exc:
            return "GeometryError", exc.code
    return (
        mesh.vertices.dtype.str,
        mesh.vertices.shape,
        mesh.vertices.tobytes(),
        mesh.faces.dtype.str,
        mesh.faces.shape,
        mesh.faces.tobytes(),
    )


def _counts() -> tuple[int, int, int]:
    stats = native_render.stats()
    return (
        stats["obj_native_reads"],
        stats["obj_declined_reads"],
        stats["obj_reference_reads"],
    )


def _number(rng: random.Random) -> str:
    value = rng.uniform(-1e4, 1e4)
    return rng.choice(
        [
            repr(value),
            f"{value:e}",
            f"{value:.3f}",
            f"{value:+.6E}",
            f"{abs(value):.0f}.",
            f".{rng.randint(0, 999)}",
            f"-0{rng.randint(0, 9)}",
            str(rng.randint(-5, 5)),
        ]
    )


def _space(rng: random.Random) -> str:
    return rng.choice([" ", "  ", "\t", " \t ", "\x0b", "\x0c", "\r"])


def _corner(rng: random.Random, vertices: int) -> str:
    index = rng.randint(1, vertices)
    reference = str(index) if rng.random() < 0.7 else str(index - vertices - 1)
    return reference + rng.choice(["", "//1", "/1", "/1/1", "/"])


def _valid_source(rng: random.Random) -> list[str]:
    s = lambda: _space(rng)  # noqa: E731
    lines = [rng.choice(["# header", "o part", "mtllib part.mtl", ""])]
    vertices = 0
    for _ in range(rng.randint(3, 60)):
        roll = rng.random()
        if roll < 0.4 or vertices < 3:
            vertices += 1
            extra = rng.choice(["", f"{s()}1.0", f"{s()}0.5 0.5 0.5"])
            lines.append(
                f"{s() if rng.random() < 0.2 else ''}v{s()}{_number(rng)}{s()}"
                f"{_number(rng)}{s()}{_number(rng)}{extra}"
            )
        elif roll < 0.5:
            lines.append(rng.choice(["vn 0 0 1", "vt 0.5 0.5", "g side", "s 1"]))
        elif roll < 0.55:
            lines.append(rng.choice(["# note", "", "   ", "usemtl a # b"]))
        else:
            corners = rng.choice([3, 3, 3, 4, 5, 7])
            lines.append(
                "f"
                + "".join(f"{s()}{_corner(rng, vertices)}" for _ in range(corners))
                + rng.choice(["", " # face", s()])
            )
    return lines


def _mutate(rng: random.Random, lines: list[str]) -> bytes:
    lines = list(lines)
    kind = rng.randrange(9)
    index = rng.randrange(len(lines))
    if kind == 0:
        del lines[index]
    elif kind == 1:
        lines.insert(index, rng.choice(["f 0 1 1", "f 1 2", "v 1 2", "f 99 1 1"]))
    elif kind == 2:
        lines[index] += rng.choice([" \\", " extra", " 1_0", " # \\"])
    elif kind == 3:
        lines[index] = lines[index].replace(
            rng.choice(["0", "1", "5", "e", "."]),
            rng.choice(["x", "1_0", "_", "inf", "nan", "1e400", "--1", "+-1", ".."]),
            1,
        )
    elif kind == 4:
        lines.insert(index, f"f 1 2 {rng.choice(['9223372036854775808', '-9' * 30])}")
    elif kind == 5:
        text = "\n".join(lines).encode()
        return text[: rng.randrange(1, len(text))]
    elif kind == 6:
        text = "\n".join(lines).encode()
        position = rng.randrange(len(text))
        return text[:position] + bytes([rng.randrange(128, 256)]) + text[position:]
    elif kind == 7:
        lines[index] = lines[index].upper()
    else:
        lines.insert(index, "f -1 -1 -1\\")
    return "\n".join(lines).encode()


class TestReadPreview:
    def test_without_the_module_the_python_reader_reads_obj(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)
        monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
        monkeypatch.setattr(native_render, "_module", None)
        path = tmp_path / "part.obj"
        path.write_bytes(PART)

        mesh = load_visual_mesh(path, ".obj")

        assert mesh.faces.tolist() == [[0, 1, 2], [2, 3, 0]]
        assert _counts() == (0, 0, 1)

    def test_a_module_without_the_obj_kernel_keeps_the_python_reader(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
        monkeypatch.setattr(native_render, "kernels", lambda: SimpleNamespace())
        path = tmp_path / "part.obj"
        path.write_bytes(PART)

        mesh = load_visual_mesh(path, ".obj")

        assert mesh.vertices[3].tolist() == [0, 10, 0]
        assert _counts() == (0, 0, 1)

    @pytest.mark.usefixtures("with_native_extension")
    def test_reads_common_preview_dialect_natively(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        path = tmp_path / "part.obj"
        path.write_bytes(PART)

        native = _load(path, native=True, monkeypatch=monkeypatch)

        assert _counts() == (1, 0, 0)
        assert native == _load(path, native=False, monkeypatch=monkeypatch)

    @pytest.mark.usefixtures("with_native_extension")
    def test_generated_sources_read_identically(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        rng = random.Random(20261215)
        path = tmp_path / "part.obj"
        valid = invalid = 0
        for case in range(800):
            lines = _valid_source(rng)
            separator = rng.choice(["\n", "\r\n"])
            payload = (
                separator.join(lines).encode() if case % 2 == 0 else _mutate(rng, lines)
            )
            path.write_bytes(payload)
            native = _load(path, native=True, monkeypatch=monkeypatch)
            reference = _load(path, native=False, monkeypatch=monkeypatch)
            assert native == reference, (case, payload[:300], native, reference)
            valid += native[0] != "GeometryError"
            invalid += native[0] == "GeometryError"
        native_reads, declined, _ = _counts()
        assert valid > 300 and invalid > 100
        assert native_reads > 500 and declined > 20

    @pytest.mark.usefixtures("with_native_extension")
    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(
                b"v 0 0 0\nf " + b"0" * 5000 + b"1 1 1\n",
                id="zero-padded-index-beyond-python-digit-limit",
            ),
            pytest.param(b"v 1_0 0 0\nv 0 0 0\nv 0 1 0\nf 1 2 3\n", id="underscore"),
            pytest.param(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 \\\n2 3\n", id="continued"),
            pytest.param(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 \\", id="open-continued"),
            pytest.param(b"v inf 0 0\nf 1 1 1\n", id="non-finite"),
        ],
    )
    def test_declined_syntax_keeps_the_python_result(
        self, tmp_path: Path, monkeypatch, payload: bytes
    ) -> None:
        path = tmp_path / "part.obj"
        path.write_bytes(payload)

        native = _load(path, native=True, monkeypatch=monkeypatch)

        assert _counts() == (0, 1, 0)
        assert native == _load(path, native=False, monkeypatch=monkeypatch)

    @pytest.mark.usefixtures("with_native_extension")
    @pytest.mark.parametrize(
        ("setting", "value", "payload"),
        [
            pytest.param(
                "mesh_max_render_triangles",
                1,
                b"v 0 0 0\nf 1 1 1\nf 1 1 1\n",
                id="triangles",
            ),
            pytest.param(
                "mesh_max_render_triangles",
                1,
                b"v 0 0 0\n" * 4 + b"f 1 1 1\n",
                id="vertices",
            ),
            pytest.param(
                "mesh_max_load_mb", 1 / 1024**2, b"v 0 0 0\nf 1 1 1\n", id="bytes"
            ),
            pytest.param(None, None, b"#" * (64 * 1024) + b"\n", id="line-bytes"),
        ],
    )
    def test_limits_refuse_identically(
        self, tmp_path: Path, monkeypatch, setting, value, payload: bytes
    ) -> None:
        if setting is not None:
            monkeypatch.setitem(_overlay, setting, value)
        path = tmp_path / "part.obj"
        path.write_bytes(payload)

        native = _load(path, native=True, monkeypatch=monkeypatch)

        assert native == ("GeometryError", "resource_limit")
        assert native == _load(path, native=False, monkeypatch=monkeypatch)

    @pytest.mark.usefixtures("with_native_extension")
    def test_the_line_count_limit_refuses(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(visual_loading, "MAX_LINES", 3)
        path = tmp_path / "part.obj"
        path.write_bytes(PART)

        assert _load(path, native=True, monkeypatch=monkeypatch) == (
            "GeometryError",
            "resource_limit",
        )
        assert _counts() == (1, 0, 0)

    @pytest.mark.usefixtures("with_native_extension")
    def test_an_expired_deadline_refuses(self, tmp_path: Path) -> None:
        path = tmp_path / "part.obj"
        path.write_bytes(PART)
        limits = ObjReadLimits(
            max_line_bytes=visual_loading.MAX_LINE_BYTES,
            max_lines=visual_loading.MAX_LINES,
            max_source_bytes=1 << 20,
            max_triangles=10,
            deadline=time.monotonic() - 1,
        )

        with path.open("rb") as source, pytest.raises(GeometryError) as refused:
            read_preview(source, limits)

        assert refused.value.code == "resource_limit"

    @pytest.mark.usefixtures("with_native_extension")
    def test_a_source_changed_during_the_read_is_refused(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        path = tmp_path / "part.obj"
        path.write_bytes(PART)
        read = native_obj.read_preview

        def read_then_append(source, limits):
            arrays = read(source, limits)
            with path.open("ab") as extra:
                extra.write(b"v 1 1 1\n")
            return arrays

        monkeypatch.setattr(visual_loading, "read_preview", read_then_append)

        with pytest.raises(GeometryError) as refused:
            load_visual_mesh(path, ".obj")

        assert refused.value.code == "invalid_source"
        assert _counts() == (1, 0, 0)

    @pytest.mark.usefixtures("with_native_extension")
    def test_a_read_error_raises_oserror(self, tmp_path: Path) -> None:
        descriptor = os.open(tmp_path, os.O_RDONLY)
        try:
            limits = ObjReadLimits(
                max_line_bytes=visual_loading.MAX_LINE_BYTES,
                max_lines=visual_loading.MAX_LINES,
                max_source_bytes=1 << 20,
                max_triangles=10,
                deadline=time.monotonic() + 60,
            )

            with pytest.raises(OSError, match="native OBJ read failed"):
                read_preview(SimpleNamespace(fileno=lambda: descriptor), limits)  # type: ignore[arg-type]
        finally:
            os.close(descriptor)

    @pytest.mark.usefixtures("with_native_extension")
    def test_the_caller_descriptor_offset_is_unmoved(self, tmp_path: Path) -> None:
        path = tmp_path / "part.obj"
        path.write_bytes(PART)
        limits = ObjReadLimits(
            max_line_bytes=visual_loading.MAX_LINE_BYTES,
            max_lines=visual_loading.MAX_LINES,
            max_source_bytes=1 << 20,
            max_triangles=10,
            deadline=time.monotonic() + 60,
        )

        with path.open("rb") as source:
            arrays = read_preview(source, limits)
            offset = os.lseek(source.fileno(), 0, os.SEEK_CUR)

        assert arrays is not None
        assert offset == 0

    @pytest.mark.usefixtures("with_native_extension")
    def test_large_sources_keep_source_order(self, tmp_path: Path, monkeypatch) -> None:
        rng = np.random.default_rng(7)
        positions = rng.uniform(-100, 100, size=(30_000, 3))
        faces = rng.integers(1, len(positions) + 1, size=(60_000, 3))
        path = tmp_path / "large.obj"
        path.write_bytes(
            b"".join(b"v %r %r %r\n" % tuple(map(float, row)) for row in positions)
            + b"vn 0 0 1\n"
            + b"".join(b"f %d//1 %d//1 %d//1\n" % tuple(row) for row in faces)
        )

        native = _load(path, native=True, monkeypatch=monkeypatch)

        assert native[1:3] == ((30_000, 3), positions.tobytes())
        assert native[4:] == ((60_000, 3), (faces - 1).astype(np.int64).tobytes())
        assert native == _load(path, native=False, monkeypatch=monkeypatch)
