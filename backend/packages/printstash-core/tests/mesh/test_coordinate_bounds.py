"""Bounds retain the producer's precision and NumPy's reduction semantics."""

import numpy as np
import pytest

from printstash_core.mesh.bounds import coordinate_bounds


class TestCoordinateBounds:
    @pytest.mark.parametrize("dtype", [np.float32, np.float64])
    @pytest.mark.parametrize(
        "case", ["single", "vertices", "triangles", "sliced", "reversed"]
    )
    def test_bounds_of_read_only_coordinates(self, dtype, case):
        rows = np.arange(60_000, dtype=dtype).reshape((-1, 3)) - 12_345
        if case == "single":
            rows = rows[:1]
        elif case == "sliced":
            rows = rows[::3]
        elif case == "reversed":
            rows = rows[::-1]
        elif case == "triangles":
            rows = rows[:19_998].reshape((-1, 3, 3))
        rows.flags.writeable = False
        before = rows.tobytes()
        axes = (0, 1) if rows.ndim == 3 else 0
        lower, upper = coordinate_bounds(rows)
        np.testing.assert_array_equal(lower, rows.min(axis=axes), strict=True)
        np.testing.assert_array_equal(upper, rows.max(axis=axes), strict=True)
        assert before == rows.tobytes()
        assert not rows.flags.writeable

    @pytest.mark.parametrize("dtype", [np.float32, np.float64])
    @pytest.mark.parametrize("nonfinite", [False, True])
    def test_tied_zeros_and_nonfinite_coordinates_match_the_original_order(
        self, dtype, nonfinite
    ):
        # A partial reduction block can end in a tie after a different sign.
        for size in (511, 512, 8192, 8_193, 19_997, 64_001):
            rng = np.random.default_rng(0)
            vertices = rng.choice([-0.0, 0.0], size=(size, 3)).astype(dtype)
            vertices[::2, 0] = 1
            vertices[::3, 1] = -2
            vertices[::5, 2] = -np.inf if nonfinite else -1
            if nonfinite:
                vertices[3::7, 2] = np.nan
                vertices[1::11, 2] = -np.nan
            lower, upper = coordinate_bounds(vertices)
            assert lower.tobytes() == vertices.min(axis=0).tobytes()
            assert upper.tobytes() == vertices.max(axis=0).tobytes()

    def test_empty_geometry_has_no_bounds(self):
        with pytest.raises(ValueError, match="zero-size array"):
            coordinate_bounds(np.empty((0, 3)))
