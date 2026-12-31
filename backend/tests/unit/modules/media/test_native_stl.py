"""Native STL reading and measurement preserve the portable results.

``TestNativeAscii`` builds ``printstash_native`` from ``backend/rust`` and
compares both readers on generated sources: equal float64 blocks, or the same
exception class and message. A facet weld must only affect the measurement,
never the source geometry.
"""

from __future__ import annotations

import random
import struct
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from printstash_core.mesh.measurements import VolumeMeasured

from app.modules.media import (
    array_measurements,
    mesh_measurements,
    native_render,
    native_stl,
    stl_reader,
)
from app.modules.media.array_measurements import geometry_from_arrays
from app.modules.media.stl_reader import STLReadLimits, iter_stl_blocks
from app.modules.media.visual_loading import VisualMesh
from tests.factories.content import binary_stl_facets
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)
from tests.fixtures.native_extension import (
    without_native_extension as without_native_extension,
)

FACET = (
    " facet normal 0 0 1\n  outer loop\n   vertex 0 0 0\n"
    "   vertex 1 0 0\n   vertex 0 1 0\n  endloop\n endfacet\n"
)


def _solid(facets: int) -> str:
    return "solid part\n" + FACET * facets + "endsolid part\n"


ONE_FACET = _solid(1)


def _read(path: Path, limits: STLReadLimits) -> np.ndarray | tuple[str, str]:
    try:
        blocks = list(iter_stl_blocks(path, limits))
    except (stl_reader.InvalidSTL, OSError) as exc:
        return type(exc).__name__, str(exc)
    return np.concatenate(blocks) if blocks else np.empty((0, 3, 3))


def _outcome(path: Path, limits: STLReadLimits, *, native: bool, monkeypatch):
    if native:
        return _read(path, limits)
    with monkeypatch.context() as patch:
        patch.setattr(native_stl, "ascii_blocks", lambda stream, limits, failure: None)
        return _read(path, limits)


def _same(native, reference) -> bool:
    if isinstance(native, tuple) or isinstance(reference, tuple):
        return native == reference
    return native.shape == reference.shape and native.tobytes() == reference.tobytes()


class TestFallback:
    def test_without_the_module_the_python_reader_reads_ascii(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)
        monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
        monkeypatch.setattr(native_render, "_module", None)
        path = tmp_path / "part.stl"
        path.write_text(ONE_FACET)

        (block,) = iter_stl_blocks(path, STLReadLimits())

        assert block.tolist() == [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]
        assert native_render.stats()["ascii_reference_reads"] == 1
        assert native_render.stats()["ascii_native_reads"] == 0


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
            f"{rng.randint(0, 99)}_{rng.randint(0, 9)}",
            str(rng.randint(-5, 5)),
        ]
    )


def _keyword(rng: random.Random, word: str) -> str:
    return "".join(c.upper() if rng.random() < 0.2 else c for c in word)


def _space(rng: random.Random) -> str:
    return rng.choice([" ", "  ", "\t", " \t ", "\x1c", "\x0b"])


def _valid_source(rng: random.Random) -> list[str]:
    lines = [f"{_keyword(rng, 'solid')} {rng.choice(['', 'name', 'two words'])}"]
    for _ in range(rng.randint(1, 30)):
        if rng.random() < 0.1:
            lines.append(rng.choice(["", "# comment", "// note", "   "]))
        s = lambda: _space(rng)  # noqa: E731
        lines.append(
            f"{s()}{_keyword(rng, 'facet')}{s()}{_keyword(rng, 'normal')}"
            f"{s()}{_number(rng)}{s()}{_number(rng)}{s()}{_number(rng)}"
        )
        lines.append(f"{s()}{_keyword(rng, 'outer')}{s()}{_keyword(rng, 'loop')}")
        for _ in range(3):
            lines.append(
                f"{s()}{_keyword(rng, 'vertex')}{s()}{_number(rng)}"
                f"{s()}{_number(rng)}{s()}{_number(rng)}{s()}"
            )
        lines.append(f"{s()}{_keyword(rng, 'endloop')}")
        lines.append(f"{s()}{_keyword(rng, 'endfacet')}")
    if rng.random() < 0.8:
        lines.append(f"{_keyword(rng, 'endsolid')} name")
    return lines


def _mutate(rng: random.Random, lines: list[str]) -> bytes:
    lines = list(lines)
    kind = rng.randrange(9)
    index = rng.randrange(len(lines))
    if kind == 0:
        del lines[index]
    elif kind == 1:
        lines.insert(index, lines[index])
    elif kind == 2:
        lines[index] += " extra"
    elif kind == 3:
        lines[index] = lines[index].replace(
            rng.choice(["0", "1", "5", "e", "."]),
            rng.choice(["x", "1__0", "_", "inf", "nan", "1e400", "--1"]),
            1,
        )
    elif kind == 4:
        lines.append("solid again")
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
        lines[index] = ""
    return "\n".join(lines).encode()


@pytest.mark.usefixtures("with_native_extension")
class TestNativeAscii:
    def test_generated_sources_read_identically(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        rng = random.Random(20261205)
        path = tmp_path / "part.stl"
        valid = invalid = 0
        for case in range(800):
            lines = _valid_source(rng)
            separator = rng.choice(["\n", "\r\n"])
            payload = (
                separator.join(lines).encode() if case % 2 == 0 else _mutate(rng, lines)
            )
            path.write_bytes(payload)
            limits = STLReadLimits(chunk_triangles=rng.choice([1, 3, 8192]))
            native = _outcome(path, limits, native=True, monkeypatch=monkeypatch)
            reference = _outcome(path, limits, native=False, monkeypatch=monkeypatch)
            assert _same(native, reference), (case, payload[:300], native, reference)
            valid += not isinstance(reference, tuple)
            invalid += isinstance(reference, tuple)
        assert valid > 300 and invalid > 100
        assert native_render.stats()["ascii_native_reads"] >= 800

    @pytest.mark.parametrize(
        "limits",
        [
            STLReadLimits(max_lines=5),
            STLReadLimits(max_line_bytes=16),
            STLReadLimits(max_source_bytes=100),
            STLReadLimits(max_triangles=1),
        ],
        ids=["lines", "line-bytes", "source-bytes", "triangles"],
    )
    def test_limits_refuse_identically(
        self, tmp_path: Path, monkeypatch, limits: STLReadLimits
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_text(_solid(2))

        native = _outcome(path, limits, native=True, monkeypatch=monkeypatch)
        reference = _outcome(path, limits, native=False, monkeypatch=monkeypatch)

        assert isinstance(reference, tuple) and reference[0] == "STLBudgetExceeded"
        assert native == reference

    def test_an_expired_deadline_refuses_before_reading(self, tmp_path: Path) -> None:
        path = tmp_path / "part.stl"
        path.write_text(ONE_FACET)

        with pytest.raises(stl_reader.STLBudgetExceeded, match="deadline"):
            list(iter_stl_blocks(path, STLReadLimits(deadline=time.monotonic() - 1)))

    def test_a_source_replaced_while_reading_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "part.stl"
        path.write_text(_solid(3))
        blocks = iter_stl_blocks(path, STLReadLimits(chunk_triangles=1))

        next(blocks)
        replacement = tmp_path / "next.stl"
        replacement.write_text(_solid(3))
        replacement.replace(path)

        with pytest.raises(stl_reader.STLSourceChanged):
            list(blocks)

    def test_a_failing_read_raises_without_touching_the_source(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        import os

        path = tmp_path / "part.stl"
        path.write_text(ONE_FACET)
        before = path.read_bytes()
        # A directory descriptor opens but every read fails (EISDIR).
        monkeypatch.setattr(
            native_stl.os, "dup", lambda fd: os.open(tmp_path, os.O_RDONLY)
        )

        with pytest.raises(OSError, match="native STL read failed"):
            list(iter_stl_blocks(path, STLReadLimits()))
        assert path.read_bytes() == before


def _facets(triangles) -> VisualMesh:
    vertices = np.array(triangles, dtype=np.float64, order="C").reshape(-1, 3)
    return VisualMesh(vertices, np.arange(len(vertices), dtype=np.int64).reshape(-1, 3))


@pytest.mark.usefixtures("with_native_extension")
class TestNativeTopology:
    @pytest.mark.parametrize(
        "kind",
        [
            "closed",
            "inverted",
            "open",
            "inconsistent",
            "collapsed",
            "nonmanifold",
            "cavity",
        ],
    )
    def test_preserves_facet_measurements(self, kind, monkeypatch):
        triangles = np.array(tetrahedron().triangles)
        if kind == "inverted":
            triangles = triangles[:, ::-1]
        elif kind == "open":
            # Even counts still need the native edge checks.
            triangles = triangles[:-2]
        elif kind == "inconsistent":
            triangles[0] = triangles[0, ::-1]
        elif kind == "collapsed":
            triangles[:, :, 0] += 1e15
        elif kind == "nonmanifold":
            triangles = np.vstack([triangles, triangles[:2]])
        elif kind == "cavity":
            inner = triangles[:, ::-1] * 0.1 + [2, 4, 5]
            triangles = np.vstack([triangles, inner]) + [1e9, -1e9, 1e9]
        source = _facets(triangles)
        vertices, faces = source.vertices.copy(), source.faces.copy()
        with monkeypatch.context() as patch:
            patch.setattr(native_render, "kernels", lambda: None)
            expected = geometry_from_arrays(source)

        actual = geometry_from_arrays(source)

        assert actual == expected
        np.testing.assert_array_equal(source.vertices, vertices)
        np.testing.assert_array_equal(source.faces, faces)

    def test_uses_first_source_vertex_in_each_weld(self, monkeypatch):
        source = _facets(tetrahedron().triangles)
        # Reordering the faces must not change the first source representative
        # of this ties-to-even weld, even if it is visited last.
        source.vertices[0, 0] = 5e-9
        faces = source.faces[::-1].copy()
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = geometry_from_arrays(VisualMesh(source.vertices, faces))

        module = native_render.kernels()
        assert module is not None
        size, value = module.measure_arrays(source.vertices, faces)

        assert tuple(size) == (10.0, 20.0, 30.0)
        assert value < 1000.0
        assert VolumeMeasured(value) == expected.volume

    @pytest.mark.parametrize("count", [1023, 1024, 1025])
    def test_preserves_the_reduction_across_facet_batches(self, count, monkeypatch):
        offsets = np.zeros((count, 1, 1, 3))
        offsets[..., 0] = np.arange(count)[:, None, None] * 100.0
        shells = np.asarray(tetrahedron().triangles) + offsets
        shells[::3] = shells[::3, :, ::-1].copy()
        source = _facets(shells)
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = geometry_from_arrays(source)

        assert geometry_from_arrays(source) == expected
        assert expected.volume == VolumeMeasured(1000 * (count - 2 * len(shells[::3])))

    def test_keeps_the_complete_facet_pass_native(self, monkeypatch):
        source = _facets(tetrahedron().triangles)
        module = native_render.kernels()
        assert module is not None
        original = module.measure_arrays

        def unexpected(*args, **kwargs):
            pytest.fail(
                "the complete facet measurement must not re-enter another kernel"
            )

        def once(*args):
            monkeypatch.setattr(module, "measure_arrays", unexpected)
            return original(*args)

        monkeypatch.setattr(module, "measure_arrays", once)
        monkeypatch.setattr(module, "indexed_volume", unexpected)
        for name in ("coordinate_bounds", "_weld", "_edge_pairs", "_component_roots"):
            monkeypatch.setattr(array_measurements, name, unexpected)
        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", unexpected)

        result = geometry_from_arrays(source)

        assert result.geometry == {
            "bbox_x_mm": 10.0,
            "bbox_y_mm": 20.0,
            "bbox_z_mm": 30.0,
            "triangle_count": 4,
            "volume_mm3": 1000.0,
        }
        assert result.volume == VolumeMeasured(1000.0)

    @pytest.mark.parametrize("unused", [8, 8192])
    def test_preserves_sparse_referenced_bounds(self, unused):
        mesh = tetrahedron()
        vertices = np.vstack([mesh.vertices, np.full((unused, 3), 1e9)])
        faces = np.asarray(mesh.faces)
        module = native_render.kernels()
        assert module is not None

        size, value = module.measure_arrays(vertices, faces)
        assert tuple(size) == (10.0, 20.0, 30.0)
        assert value == 1000.0
        result = geometry_from_arrays(VisualMesh(vertices, faces))

        assert result.geometry["bbox_x_mm"] == 10.0
        assert result.volume == VolumeMeasured(1000.0)

    @pytest.mark.parametrize(
        "case", ["closed", "seam", "open", "coincident", "winding", "nonmanifold"]
    )
    def test_resolves_indexed_source_arrays_in_one_call(self, case, monkeypatch):
        mesh = tetrahedron()
        vertices, faces = np.array(mesh.vertices), np.array(mesh.faces)
        if case == "seam":
            vertices = np.vstack((vertices, vertices[0]))
            faces[0, 0] = 4
        elif case == "open":
            faces = faces[:2]
        elif case == "coincident":
            # Merging these already-closed shells would turn every edge into
            # a four-way incidence, losing their two positive contributions.
            vertices = np.vstack((vertices, vertices))
            faces = np.vstack((faces, faces + 4))
        elif case == "winding":
            faces[0] = faces[0, ::-1]
        elif case == "nonmanifold":
            faces = np.vstack((faces, faces[:2]))
        source = VisualMesh(vertices, faces)
        before = vertices.tobytes(), faces.tobytes()
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = geometry_from_arrays(source)
        module = native_render.kernels()
        assert module is not None
        original = module.measure_arrays
        calls = []

        def observe(v, f):
            calls.append((len(v), len(f)))
            return original(v, f)

        def unexpected(*args, **kwargs):
            pytest.fail("the native source must not enter a second geometry pass")

        monkeypatch.setattr(module, "measure_arrays", observe)
        monkeypatch.setattr(module, "indexed_volume", unexpected)
        for name in ("_weld", "coordinate_bounds", "_edge_pairs", "_component_roots"):
            monkeypatch.setattr(array_measurements, name, unexpected)
        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", unexpected)

        actual = geometry_from_arrays(source)

        assert calls == [(len(vertices), len(faces))]
        assert (vertices.tobytes(), faces.tobytes()) == before
        assert actual == expected
        if case == "coincident":
            assert actual.volume == VolumeMeasured(2000.0)
        elif case == "seam":
            assert actual.volume == VolumeMeasured(1000.0)

    def test_keeps_representatives_in_source_order(self, monkeypatch):
        mesh = tetrahedron()
        points = np.array(mesh.vertices)
        vertices = np.vstack((points[0], points, points[0], [1e10] * 3))
        vertices[1, 0] = 5e-9
        faces = np.array(mesh.faces) + 1
        faces[1:][faces[1:] == 1] = 5
        source = VisualMesh(vertices, faces[::-1].copy())
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = geometry_from_arrays(source)

        actual = geometry_from_arrays(source)

        assert actual == expected
        assert actual.geometry["bbox_x_mm"] == 10.0
        assert isinstance(actual.volume, VolumeMeasured)
        assert actual.volume.value_mm3 < 1000.0

    @pytest.mark.parametrize("index", [-1, 4, 2**32])
    def test_rejects_out_of_range_indices_after_repeated_corners(self, index):
        module = native_render.kernels()
        assert module is not None
        faces = np.array([[1, 0, 1], [1, 2, index]], dtype=np.int64)
        with pytest.raises(ValueError, match="invalid_facet_index"):
            module.measure_arrays(np.zeros((4, 3)), faces)

    @pytest.mark.parametrize("degenerate", [False, True])
    def test_accepts_the_vertex_bound_for_paired_edges(self, degenerate):
        a, b, c = np.eye(3)
        triangles = [[a, a, b], [a, a, c]] if degenerate else [[a, b, c], [c, b, a]]
        source = _facets(triangles)

        module = native_render.kernels()
        assert module is not None
        size, value = module.measure_arrays(source.vertices, source.faces)

        assert tuple(size) == (1.0, 1.0, 1.0)
        assert value == 0.0

    def test_uses_the_first_face_of_each_shell(self):
        triangles = np.asarray(tetrahedron().triangles)
        source = _facets(np.stack([triangles, triangles + [1e10, -1e10, 4e9]], axis=1))
        module = native_render.kernels()
        assert module is not None

        _, value = module.measure_arrays(source.vertices, source.faces)

        assert value == 2000.0

    @pytest.mark.parametrize("layout", ["strided", "indices", "unaligned"])
    def test_skips_native_welding_for_other_layouts(self, layout, monkeypatch):
        source = _facets(tetrahedron().triangles)
        if layout == "indices":
            source = VisualMesh(
                source.vertices, np.repeat(source.faces, 2, axis=0)[::2]
            )
        elif layout == "unaligned":
            scratch = bytearray(source.vertices.nbytes + 1)
            vertices = np.ndarray(
                source.vertices.shape, np.float64, buffer=scratch, offset=1
            )
            vertices[:] = source.vertices
            source = VisualMesh(vertices, source.faces)
        else:
            source = VisualMesh(
                np.repeat(source.vertices, 2, axis=0)[::2], source.faces
            )

        def unexpected(*args):
            pytest.fail("unexpected native facet call")

        monkeypatch.setattr(native_render.kernels(), "measure_arrays", unexpected)

        assert geometry_from_arrays(source).volume == VolumeMeasured(1000)

    def test_propagates_a_native_topology_failure(self, monkeypatch):
        def fail(*args):
            raise RuntimeError("facet failure")

        monkeypatch.setattr(native_render.kernels(), "measure_arrays", fail)

        with pytest.raises(RuntimeError, match="facet failure"):
            geometry_from_arrays(_facets(tetrahedron().triangles))

    @pytest.mark.parametrize(
        "defect",
        [
            "empty",
            "large",
            "faces",
            "vertices",
            "strided",
            "nan",
            "negative",
            "past-end",
        ],
    )
    def test_rejects_invalid_facet_buffers(self, defect):
        source = _facets(tetrahedron().triangles)
        vertices, faces = source.vertices, source.faces
        if defect == "empty":
            vertices, faces = vertices[:0], faces[:0]
        elif defect == "large":
            faces = np.empty((2_000_001, 3), dtype=np.int64)
        elif defect == "faces":
            faces = faces.reshape(-1, 2)
        elif defect == "vertices":
            vertices = vertices[:-1]
        elif defect == "strided":
            faces = faces[::-1]
        elif defect == "nan":
            vertices[0, 0] = np.nan
        elif defect == "negative":
            faces[-1, -1] = -1
        else:
            faces[0, 0] = len(vertices)
        module = native_render.kernels()
        assert module is not None

        with pytest.raises(ValueError, match="invalid_facet"):
            module.measure_arrays(vertices, faces)


class TestPortableFacetPath:
    @pytest.mark.parametrize(
        "extension", ["with_native_extension", "without_native_extension"]
    )
    def test_keeps_the_portable_facet_path_without_a_kernel(
        self, extension, request, monkeypatch
    ):
        request.getfixturevalue(extension)
        if extension == "with_native_extension":
            monkeypatch.delattr(native_render.kernels(), "measure_arrays")

        assert geometry_from_arrays(
            _facets(tetrahedron().triangles)
        ).volume == VolumeMeasured(1000)


@pytest.mark.usefixtures("with_native_extension")
class TestBinaryDestination:
    def test_writes_each_record_to_its_final_position(self, tmp_path, monkeypatch):
        source = tmp_path / "mesh.stl"
        coordinates: list[tuple[tuple[float, float, float], ...]] = [
            ((-0.0, i, 0.125), (i + 1, -3.2, 0.0), (0.25, 1, i / 3)) for i in range(5)
        ]
        data = bytearray(binary_stl_facets(coordinates))
        struct.pack_into("<f", data, 84, np.nan)
        data[-2:] = b"\xff\xff"
        source.write_bytes(data)
        module = native_render.kernels()
        assert module is not None
        original = module.decode_binary_into
        slices = []

        def observe(block, out):
            original(block, out)
            slices.append(out)

        def redundant(*args):
            pytest.fail("native loading must write directly into the final buffer")

        monkeypatch.setattr(module, "decode_binary_into", observe)
        monkeypatch.setattr(stl_reader, "_portable_binary_into", redundant)
        facets = stl_reader.read_stl_triangles(
            source, limits=STLReadLimits(chunk_triangles=2)
        )
        expected = np.asarray(coordinates, dtype="<f4").astype(np.float64)
        assert facets.tobytes() == expected.tobytes()
        assert [len(block) for block in slices] == [2, 2, 1]
        assert all(np.shares_memory(facets, block) for block in slices)

    @pytest.mark.parametrize(
        "case", ["rank", "length", "stride", "readonly", "short", "over_cap"]
    )
    def test_rejects_a_mismatched_native_destination(self, case):
        module = native_render.kernels()
        assert module is not None
        n = 8193 if case == "over_cap" else 2
        block = bytes(50 * n - (case == "short"))
        target = np.full((n, 3, 3), 9.0)
        if case == "rank":
            target = target.reshape(n, 9)
        elif case == "length":
            target = target[:1]
        elif case == "stride":
            target = target[:, ::-1]
        elif case == "readonly":
            target.setflags(write=False)
        with pytest.raises(ValueError, match="invalid_binary_stl_"):
            module.decode_binary_into(block, target)
        assert np.all(target == 9.0)

    @pytest.mark.parametrize("bad", [np.nan, -np.inf, np.inf])
    @pytest.mark.parametrize("native", [False, True])
    def test_refuses_bad_coordinates_during_materialization(
        self, tmp_path, monkeypatch, bad, native
    ):
        source = tmp_path / "mesh.stl"
        data = bytearray(binary_stl_facets([((0, 0, 0), (1, 0, 0), (0, 1, 0))] * 3))
        struct.pack_into("<f", data, 84 + 2 * 50 + 44, bad)
        source.write_bytes(data)
        if not native:
            monkeypatch.setattr(native_render, "kernels", lambda: None)
        with pytest.raises(stl_reader.InvalidSTL, match="non-finite coordinate"):
            stl_reader.read_stl_triangles(
                source, limits=STLReadLimits(chunk_triangles=2)
            )

    @pytest.mark.parametrize("native", [False, True])
    @pytest.mark.parametrize("ascii_source", [False, True])
    def test_completes_one_materialization_without_reopening_the_header(
        self, tmp_path, monkeypatch, native, ascii_source
    ):
        source = tmp_path / "mesh.stl"
        coordinates: list[tuple[tuple[float, float, float], ...]] = [
            ((0, 0, 0), (1, 0, 0), (0, 1, 0))
        ] * 3
        source.write_bytes(
            _solid(3).encode("ascii")
            if ascii_source
            else binary_stl_facets(coordinates)
        )
        if not native:
            monkeypatch.setattr(native_render, "kernels", lambda: None)
        original = Path.open
        opens = []

        def observe(path, *args, **kwargs):
            if path == source:
                opens.append(path)
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", observe)
        actual = stl_reader.materialize_stl(
            source, limits=STLReadLimits(chunk_triangles=2)
        )
        np.testing.assert_array_equal(actual.triangles, coordinates)
        assert opens == [source]
