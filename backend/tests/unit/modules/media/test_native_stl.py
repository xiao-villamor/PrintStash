"""The native ASCII STL reader matches the Python reader, or is not used.

``TestNativeAscii`` builds ``printstash_native`` from ``backend/rust`` and
compares both readers on generated sources: equal float64 blocks, or the same
exception class and message.
"""

from __future__ import annotations

import random
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from app.modules.media import native_render, native_stl, stl_reader
from app.modules.media.stl_reader import STLReadLimits, iter_stl_blocks
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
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
