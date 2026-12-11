"""The floor grid paints through whichever painter the current scope installed."""

from __future__ import annotations

import numpy as np
import pytest

from printstash_core.mesh import floor_grid
from printstash_core.mesh.floor_grid import floor_grid_painter, paint_floor_grid


def _scene() -> tuple:
    rgba = np.zeros((4, 4, 4), dtype=np.uint8)
    rotation = np.eye(3)
    return rgba, rotation, np.zeros(3), np.ones(3), (0.0, 0.0), 1.0


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(
        self, rgba, rotation, bounds_min, bounds_max, view_center, scale, **kw
    ):
        self.calls.append({"rgba": rgba, "scale": scale, **kw})


class TestFloorGridPainter:
    def test_paints_with_the_painter_installed_by_the_scope(self) -> None:
        painter = _Recorder()
        scene = _scene()

        with floor_grid_painter(painter):
            paint_floor_grid(*scene, scale_y=2.0, samples=1.5)

        assert len(painter.calls) == 1
        assert painter.calls[0]["rgba"] is scene[0]
        assert painter.calls[0]["scale_y"] == 2.0
        assert painter.calls[0]["samples"] == 1.5

    def test_restores_the_reference_when_the_scope_exits(self, monkeypatch) -> None:
        painter = _Recorder()
        reference = _Recorder()
        monkeypatch.setattr(floor_grid, "paint_reference", reference)

        with floor_grid_painter(painter):
            pass
        paint_floor_grid(*_scene())

        assert painter.calls == []
        assert len(reference.calls) == 1

    def test_restores_the_outer_painter_after_a_failure(self) -> None:
        outer = _Recorder()
        inner = _Recorder()

        with floor_grid_painter(outer):
            with pytest.raises(RuntimeError), floor_grid_painter(inner):
                raise RuntimeError("render failed")
            paint_floor_grid(*_scene())

        assert inner.calls == []
        assert len(outer.calls) == 1

    def test_a_none_scope_paints_with_the_reference(self, monkeypatch) -> None:
        outer = _Recorder()
        reference = _Recorder()
        monkeypatch.setattr(floor_grid, "paint_reference", reference)

        with floor_grid_painter(outer), floor_grid_painter(None):
            paint_floor_grid(*_scene())

        assert outer.calls == []
        assert len(reference.calls) == 1
