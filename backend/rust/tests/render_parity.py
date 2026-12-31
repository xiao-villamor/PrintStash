"""Byte parity of the PyO3 render kernels against the NumPy references.

Usage, from ``backend``:
    python rust/tests/render_parity.py <printstash_native shared library>

Checks ``app.modules.media.native_render`` (the application's adapter) with
the given build. Needs the backend environment (NumPy, Pillow, trimesh).
"""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import numpy as np


def load(name, path):
    spec = spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def rotation(rng):
    q, r = np.linalg.qr(rng.normal(size=(3, 3)))
    q = q * np.sign(np.diag(r))
    return q * np.array([1, -1, -1])[:, None] if q[2, 2] >= -1e-6 else q


def floor_grid_cases(adapter, reference, select_view, cases=600):
    """Random views, bounds, masks and the scalar types every caller passes."""
    rng = np.random.default_rng(20261205)
    painted = 0
    sizes = [(1280, 960), (640, 480), (160, 120), (37, 23), (1, 1)]
    for index in range(cases):
        rot = (
            select_view(rng.normal(size=(50, 3)).astype(np.float32) * [5, 5, 0.3])
            if index % 7 == 0
            else rotation(rng)
        )
        width, height = sizes[index % len(sizes)]
        low = (rng.normal(size=3) * 10 ** rng.uniform(-2, 3)).astype(np.float32)
        high = (low + np.abs(rng.normal(size=3)) * 10 ** rng.uniform(-3, 3)).astype(
            np.float32
        )
        corners = np.array(np.meshgrid(*zip(low, high, strict=True))).reshape(3, -1).T
        view = corners.astype(np.float32) @ rot.T.astype(np.float32)
        extent = np.maximum(view.max(0) - view.min(0), 1e-6)
        scale = min(width * 0.8 / float(extent[0]), height * 0.8 / float(extent[1]))
        middle = (view.max(0) + view.min(0)) * 0.5
        args = [
            rot,
            low,
            high,
            (float(middle[0]), float(middle[1])),
            scale * rng.uniform(0.3, 1.5),
        ]
        kind = index % 4
        if kind == 1:  # streaming worker: float64 bounds and NumPy view centre
            args[1:4] = [
                low.astype(np.float64),
                high.astype(np.float64),
                np.asarray(args[3]),
            ]
        elif kind == 2:  # a NumPy float64 scale is a strong operand
            args[4] = np.float64(args[4])
        frame = np.zeros((height, width, 4), np.uint8)
        frame[..., :3] = rng.integers(0, 256, size=(height, width, 3))
        mask = rng.random((height, width)) < rng.choice([0, 0.3, 0.9])
        frame[mask, 3] = rng.integers(1, 256, size=int(mask.sum()))
        options = {"samples": int(rng.choice([1, 2]))}
        if index % 5 == 0:
            options["scale_y"] = float(10 ** rng.uniform(-1, 3))
        expected, actual = frame.copy(), frame.copy()
        reference(expected, *args, **options)
        adapter.paint_floor_grid(actual, *args, **options)
        assert np.array_equal(expected, actual), f"floor grid case {index} differs"
        painted += bool((expected != frame).any())
    assert painted > cases // 4, "too few cases painted the grid"
    # Unsupported layouts use the reference rather than failing.
    frame = np.zeros((48, 64, 4), np.uint8)
    expected, actual = frame.copy(), np.asfortranarray(frame.copy())
    args = (
        rotation(rng),
        np.zeros(3, np.float32),
        np.ones(3, np.float32),
        (0.5, 0.5),
        30.0,
    )
    reference(expected, *args)
    adapter.paint_floor_grid(actual, *args)
    assert np.array_equal(expected, actual)


def torus(around, section, layers):
    import trimesh

    u = np.linspace(0, 2 * np.pi, around, endpoint=False)[:, None]
    v = np.linspace(0, 2 * np.pi, section, endpoint=False)[None, :]
    distance = 4 + np.cos(v) * (1 + 0.1 * np.cos(7 * u))
    xyz = np.stack(
        np.broadcast_arrays(distance * np.cos(u), distance * np.sin(u), np.sin(v)),
        axis=-1,
    ).reshape(-1, 3)
    grid = np.arange(len(xyz)).reshape(around, section)
    east = np.roll(grid, -1, axis=0)
    south = np.roll(grid, -1, axis=1)
    diagonal = np.roll(east, -1, axis=1)
    faces = np.stack(
        (
            np.stack((grid, east, diagonal), axis=-1),
            np.stack((grid, diagonal, south), axis=-1),
        ),
        axis=-2,
    ).reshape(-1, 3)
    shift = np.array([0.0, 0.0, 0.12])
    return trimesh.Trimesh(
        vertices=np.concatenate([xyz + shift * layer for layer in range(layers)]),
        faces=np.concatenate([faces + len(xyz) * layer for layer in range(layers)]),
        process=False,
    )


def cover_cases(adapter, core):
    """Whole covers (WebP bytes) for studio and matte shading, native and fallback."""

    from app.modules.media.native_camera import StudioRasteriser

    def render(mesh, rasterise, matte=False):
        return core.render_mesh_thumbnail(
            mesh,
            "fixture",
            640,
            480,
            rasterise_triangles=rasterise,
            output_format="WEBP",
            matte=matte,
        )

    for mesh in (torus(36, 16, 1), torus(240, 150, 1), torus(180, 90, 4)):
        studio = render(mesh, core._rasterise_triangles)
        assert studio is not None
        assert render(mesh, adapter.rasterise) == studio, "native shading differs"
        assert render(mesh, StudioRasteriser()) == studio, "studio camera differs"
        # Matte covers use another shader: hits and normals stay native, NumPy shades.
        assert render(mesh, adapter.rasterise, matte=True) == render(
            mesh, core._rasterise_triangles, matte=True
        )
        # A failed self-check keeps NumPy shading and the same bytes.
        saved = dict(adapter._verified)
        adapter._verified.update(
            {key: (False, owner) for key, (_, owner) in saved.items()}
        )
        try:
            assert render(mesh, adapter.rasterise) == studio
            assert render(mesh, StudioRasteriser()) == studio
        finally:
            adapter._verified.clear()
            adapter._verified.update(saved)
    assert adapter._verified and all(ok for ok, _ in adapter._verified.values()), (
        "self-check did not pass"
    )


def main():
    load("printstash_native", Path(sys.argv[1]).resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from printstash_core.mesh import rasterizer as core
    from printstash_core.mesh.floor_grid import paint_reference

    from app.modules.media import native_render as adapter

    assert adapter.kernels() is not None, adapter.stats()
    floor_grid_cases(adapter, paint_reference, core._select_view_rotation)
    cover_cases(adapter, core)
    print("render parity: ok")


if __name__ == "__main__":
    main()
