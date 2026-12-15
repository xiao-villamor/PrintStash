"""Basic measurements over bounded source arrays, without a topology object.

The STL consumer uses the same 1e-8 vertex weld and component-relative float64
integral as the canonical mesh path. Rendering owns a separate float32 copy;
these source buffers are never centred, rounded or mutated in place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from printstash_core.mesh.bounds import coordinate_bounds
from printstash_core.mesh.measurements import (
    VolumeMeasured,
    VolumeUnavailable,
    VolumeUnavailableCause,
    validate_geometry_extents,
    volume_value,
)

from app.modules.media.mesh_contracts import MeshMeasurements
from app.modules.media.mesh_measurements import (
    facet_measurements,
    indexed_volume,
    positive_volume,
    signed_component_integral,
    triangle_count_permits_closure,
)

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from app.modules.media.mesh_contracts import Geometry
    from app.modules.media.visual_loading import VisualMesh


def _edge_pairs(faces: NDArray[np.int64]) -> tuple[NDArray[np.int64] | None, bool]:
    import numpy as np

    edges = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    ordered = np.sort(edges, axis=1)
    # Source policy bounds vertices far below sqrt(int64.max), so the packed
    # key is exact, with no hash collision or coordinate quantization.
    width = int(faces.max()) + 1
    if width > 3_000_000_000:
        raise ValueError("source_index_range_exceeded")
    keys = ordered[:, 0] * width + ordered[:, 1]
    order = np.argsort(keys, kind="stable")
    keys = keys[order]
    boundaries = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1, len(keys)]
    if np.any(np.diff(boundaries) != 2):
        return None, False
    pairs = order.reshape(-1, 2)
    winding = bool(np.all(edges[pairs[:, 0], 0] == edges[pairs[:, 1], 1]))
    return pairs // 3, winding


def _component_roots(pairs, size):
    """Return the first face of each connected component for every face.

    Small native workers avoid importing the sparse-matrix stack just to find
    components. Integer hooking joins component roots; pointer jumping flattens
    each tree. Parents only move toward smaller indices, so cycles cannot form.
    Large or unusually slow graphs retain the sparse implementation.
    """
    import numpy as np

    if size <= 262_144:
        parent = np.arange(size, dtype=np.int64)
        for _ in range(64):
            before = parent.copy()
            left, right = parent[pairs[:, 0]], parent[pairs[:, 1]]
            np.minimum.at(parent, np.maximum(left, right), np.minimum(left, right))
            while True:
                shortcut = parent[parent]
                if np.array_equal(shortcut, parent):
                    break
                parent = shortcut
            if np.array_equal(before, parent):
                return parent

    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    rows, columns = pairs.T
    graph = coo_matrix(
        (np.ones(len(rows), dtype=np.int8), (rows, columns)), shape=(size, size)
    ).tocsr()
    count, labels = connected_components(graph, directed=False)
    first = np.full(count, size, dtype=np.int64)
    np.minimum.at(first, labels, np.arange(size))
    return first[labels]


def geometry_from_arrays(source: VisualMesh) -> MeshMeasurements:
    """Measure admitted, nonempty source arrays with position-only topology.

    STL and the qualified untextured OBJ loader preserve source topology.
    OBJ normal seams are present in its indexed source arrays; as in the
    canonical mesh.copy().merge_vertices() path, the measurement-only weld
    discards cached normals. Textured OBJ stays with the analytical loader.
    """
    import numpy as np

    vertices, faces = source.vertices, source.faces
    if len(vertices) == faces.size and triangle_count_permits_closure(len(faces)):
        result = facet_measurements(vertices, faces)
        if result is not None:
            size, signed = result
            geometry = _geometry(size, len(faces))
            volume = positive_volume(signed)
            geometry["volume_mm3"] = volume_value(volume)
            return MeshMeasurements(geometry, volume)

    if len(vertices) <= faces.nbytes and np.min(faces, initial=0) >= 0:
        # A membership bitmap is bounded by the existing index buffer. It
        # produces the same sorted vertex IDs without hashing every corner.
        referenced = np.zeros(len(vertices), dtype=np.bool_)
        referenced[faces] = True
        used = None if np.all(referenced) else np.flatnonzero(referenced)
        points = vertices if used is None else vertices[used]
        del referenced
    else:
        used = np.unique(faces)
        points = vertices[used]
    lower, upper = coordinate_bounds(points)
    bounds = upper - lower
    geometry = _geometry(
        (float(bounds[0]), float(bounds[1]), float(bounds[2])), len(faces)
    )
    volume = _volume(source, points, used)
    geometry["volume_mm3"] = volume_value(volume)
    return MeshMeasurements(geometry, volume)


def _geometry(bounds: tuple[float, float, float], count: int) -> Geometry:
    geometry = MeshMeasurements.unavailable().geometry.copy()
    geometry.update(
        bbox_x_mm=bounds[0],
        bbox_y_mm=bounds[1],
        bbox_z_mm=bounds[2],
        triangle_count=count,
    )
    validate_geometry_extents(geometry)
    return geometry


def _weld(
    source: VisualMesh, points: NDArray[np.float64], used: NDArray[np.int64] | None
) -> tuple[NDArray[np.float64], NDArray[np.int64]]:
    import numpy as np

    # Match the existing merge tolerance and first source representative.
    # Quantized coordinates are keys only, never measurement coordinates.
    with np.errstate(invalid="ignore", over="ignore"):
        quantized = np.round(points * 1e8).astype(np.int64)
    order = np.lexsort((quantized[:, 2], quantized[:, 1], quantized[:, 0]))
    sorted_keys = quantized[order]
    starts = np.r_[True, np.any(sorted_keys[1:] != sorted_keys[:-1], axis=1)]
    first = order[np.flatnonzero(starts)]
    inverse = np.empty(len(order), dtype=np.int64)
    inverse[order] = np.cumsum(starts) - 1
    if used is None:
        mapping = inverse
    else:
        mapping = np.zeros(len(source.vertices), dtype=np.int64)
        mapping[used] = inverse
    return points[first], mapping[source.faces]


def _volume(
    source: VisualMesh, points: NDArray[np.float64], used: NDArray[np.int64] | None
) -> VolumeMeasured | VolumeUnavailable:
    vertices, faces = source.vertices, source.faces
    if not triangle_count_permits_closure(len(faces)):
        return VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT)
    independent = len(points) == faces.size
    # Indexed sources may close before the position-only weld. When the
    # extension resolves a topology, never rebuild its edges in Python.
    if not independent:
        indexed = indexed_volume(vertices, faces)
        if indexed is not None:
            if (
                not isinstance(indexed, VolumeUnavailable)
                or indexed.cause is not VolumeUnavailableCause.NOT_WATERTIGHT
            ):
                return positive_volume(indexed)
        else:
            pairs, winding = _edge_pairs(faces)
            if pairs is not None:
                return _paired_volume(vertices, faces, pairs, winding)

    vertices, faces = _weld(source, points, used)
    merged = indexed_volume(vertices, faces)
    if merged is not None:
        return positive_volume(merged)
    pairs, winding = _edge_pairs(faces)
    if pairs is None:
        return VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT)
    return _paired_volume(vertices, faces, pairs, winding)


def _paired_volume(
    vertices: NDArray[np.float64],
    faces: NDArray[np.int64],
    pairs: NDArray[np.int64],
    winding: bool,
) -> VolumeMeasured | VolumeUnavailable:
    if not winding:
        return VolumeUnavailable(VolumeUnavailableCause.INCONSISTENT_WINDING)

    roots = _component_roots(pairs, len(faces))
    return positive_volume(
        signed_component_integral(vertices, faces, roots, faces[:, 0])
    )
