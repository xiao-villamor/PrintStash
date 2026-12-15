"""Source-precision mesh dimensions and signed volume evidence.

Measurement never repairs winding or changes source buffers. Optional similarity
analysis and rendering have separate owners and budgets.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from printstash_core.mesh.measurements import (
    VolumeMeasured,
    VolumeMeasurement,
    VolumeUnavailable,
    VolumeUnavailableCause,
    validate_geometry_extents,
    volume_value,
)

from app.core.logging import get_logger
from app.modules.media import native_render
from app.modules.media.mesh_contracts import MeshMeasurements

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray
    from trimesh import Trimesh

logger = get_logger(__name__)
_VOLUME_INTEGRAL_BATCH_FACES = 4096


def triangle_count_permits_closure(face_count: int) -> bool:
    """Every one of the 3F edge occurrences needs a partner for volume.

    Welding reindexes corners without removing triangles. An odd face count
    rules out paired edges even after welding. Even counts still need the
    full topology and winding checks.
    """
    return face_count % 2 == 0


def signed_batch_volume(
    vertices: NDArray[np.float64],
    faces: NDArray[np.int64],
    origins: NDArray[np.int64],
) -> float:
    """The volume term of Trimesh's surface integral, in its reduction order.

    Subtract the component origin first. Using consecutive edges
    and summing each batch before division preserves the source precision
    without allocating the centroid and inertia terms of mass_properties.
    """
    import numpy as np

    triangles = vertices[faces]
    triangles -= vertices[origins][:, None, :]
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    cross_x = (b[:, 1] - a[:, 1]) * (c[:, 2] - b[:, 2]) - (b[:, 2] - a[:, 2]) * (
        c[:, 1] - b[:, 1]
    )
    return float(np.sum(cross_x * (a[:, 0] + b[:, 0] + c[:, 0])) / 6.0)


def native_measurement_layout(
    vertices: NDArray[np.float64], faces: NDArray[np.int64]
) -> bool:
    import numpy as np
    from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES

    return (
        vertices.dtype == np.float64
        and faces.dtype == np.int64
        and 0 < len(vertices) <= 3 * MAX_ANALYSIS_FACES
        and 0 < len(faces) <= MAX_ANALYSIS_FACES
        and all(x.flags.c_contiguous and x.flags.aligned for x in (vertices, faces))
    )


def _finite_integral(value: float) -> float | VolumeUnavailable:
    if not math.isfinite(value):
        return VolumeUnavailable(VolumeUnavailableCause.NONFINITE_INTEGRAL)
    return value


def native_signed_integral(raw: float | str) -> float | VolumeUnavailable:
    if isinstance(raw, str):
        return VolumeUnavailable(VolumeUnavailableCause(raw))
    return _finite_integral(raw)


def measure_arrays(
    vertices: NDArray[np.float64], faces: NDArray[np.int64]
) -> tuple[tuple[float, float, float], float | VolumeUnavailable] | None:
    """Resolve position-only source geometry before building any Python index."""
    kernel = getattr(native_render.kernels(), "measure_arrays", None)
    if kernel is None or not native_measurement_layout(vertices, faces):
        return None
    result = kernel(vertices, faces)
    if result is None:
        # The portable bounds owner classifies out-of-range extents.
        return None
    size, integral = result
    return (size[0], size[1], size[2]), native_signed_integral(integral)


def indexed_volume(
    vertices: NDArray[np.float64], faces: NDArray[np.int64]
) -> float | VolumeUnavailable | None:
    """Report closure, winding or the signed integral without welding."""
    kernel = getattr(native_render.kernels(), "indexed_volume", None)
    if kernel is None or not native_measurement_layout(vertices, faces):
        return None
    return native_signed_integral(kernel(vertices, faces))


def signed_mesh_integral(mesh: Trimesh) -> float | VolumeUnavailable:
    """Return a finite signed integral for already-closed, consistent surfaces.

    Orientation is retained, including negative cavity contributions and zero.
    Callers own topology admission and positive aggregate classification.
    """
    import numpy as np
    import trimesh

    labels = trimesh.graph.connected_component_labels(
        mesh.face_adjacency, node_count=len(mesh.faces)
    )
    # Every face receives a component, including disconnected singleton nodes.
    first = np.full(int(labels.max()) + 1, len(mesh.faces), dtype=np.int64)
    np.minimum.at(first, labels, np.arange(len(mesh.faces)))
    faces = np.asarray(mesh.faces)
    return signed_component_integral(
        np.asarray(mesh.vertices), faces, labels, faces[first, 0]
    )


def signed_component_integral(
    vertices: NDArray[np.float64],
    faces: NDArray[np.int64],
    labels: NDArray[np.int64],
    origins: NDArray[np.int64],
) -> float | VolumeUnavailable:
    """Integrate in face order, relative to each component's first vertex."""
    # A portable topology stays portable. Native measurements reduce all
    # their components before crossing the extension boundary.

    integrals: list[float] = []
    for offset in range(0, len(faces), _VOLUME_INTEGRAL_BATCH_FACES):
        end = min(offset + _VOLUME_INTEGRAL_BATCH_FACES, len(faces))
        # Gather only this batch; never cache expanded source .triangles.
        integral = signed_batch_volume(
            vertices, faces[offset:end], origins[labels[offset:end]]
        )
        if not math.isfinite(integral):
            return VolumeUnavailable(VolumeUnavailableCause.NONFINITE_INTEGRAL)
        integrals.append(integral)
    try:
        total = math.fsum(integrals)
    except OverflowError:
        return VolumeUnavailable(VolumeUnavailableCause.NONFINITE_INTEGRAL)
    return _finite_integral(total)


def positive_volume(
    integral: float | VolumeUnavailable,
) -> VolumeMeasured | VolumeUnavailable:
    if isinstance(integral, VolumeUnavailable):
        return integral
    if integral <= 0:
        return VolumeUnavailable(VolumeUnavailableCause.NON_POSITIVE_INTEGRAL)
    return VolumeMeasured(integral)


def _has_sequential_facets(mesh: Trimesh) -> bool:
    """Recognize independent STL facet indices without building edge topology.

    Each consecutive triple owns its vertices, so no two faces can share an
    indexed edge. This proves only that welding is required before evaluating
    volume; the welded copy still follows every canonical topology check.
    """
    import numpy as np

    faces = mesh.faces
    if len(mesh.vertices) != faces.size:
        return False
    for offset in range(0, len(faces), _VOLUME_INTEGRAL_BATCH_FACES):
        end = min(offset + _VOLUME_INTEGRAL_BATCH_FACES, len(faces))
        expected = np.arange(offset * 3, end * 3).reshape(-1, 3)
        if not np.array_equal(faces[offset:end], expected):
            return False
    return True


def _source_volume(mesh: Trimesh) -> VolumeMeasured | VolumeUnavailable:
    import numpy as np

    # A closed indexed surface needs neither a Trimesh edge table nor a
    # second connectivity pass. Only an open source can require a weld.
    if not _has_sequential_facets(mesh):
        raw = indexed_volume(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        if raw is not None:
            if (
                not isinstance(raw, VolumeUnavailable)
                or raw.cause is not VolumeUnavailableCause.NOT_WATERTIGHT
            ):
                return positive_volume(raw)
        elif mesh.is_watertight:
            return _portable_closed_volume(mesh)

    # Trimesh owns seam rules for textured and normal-bearing formats.
    # A measurement-only copy must never repair winding on the source.
    measured = mesh.copy()
    measured.merge_vertices()
    merged = indexed_volume(np.asarray(measured.vertices), np.asarray(measured.faces))
    if merged is not None:
        return positive_volume(merged)
    if not measured.is_watertight:
        return VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT)
    return _portable_closed_volume(measured)


def _portable_closed_volume(mesh: Trimesh) -> VolumeMeasured | VolumeUnavailable:
    if not mesh.is_winding_consistent:
        return VolumeUnavailable(VolumeUnavailableCause.INCONSISTENT_WINDING)
    return positive_volume(signed_mesh_integral(mesh))


def geometry_from_mesh(mesh: Trimesh | None) -> MeshMeasurements:
    unavailable = MeshMeasurements.unavailable()
    if mesh is None:
        return unavailable
    out = unavailable.geometry.copy()
    volume: VolumeMeasurement = unavailable.volume

    if mesh.vertices.shape[0] > 0:
        # Persist source precision; display formatting belongs to consumers.
        bounds = mesh.bounds
        out["bbox_x_mm"] = float(bounds[1][0]) - float(bounds[0][0])
        out["bbox_y_mm"] = float(bounds[1][1]) - float(bounds[0][1])
        out["bbox_z_mm"] = float(bounds[1][2]) - float(bounds[0][2])

    if mesh.faces is not None and len(mesh.faces) > 0:
        out["triangle_count"] = len(mesh.faces)

    validate_geometry_extents(out)
    if out["triangle_count"] is None:
        return MeshMeasurements(out, volume)
    if not triangle_count_permits_closure(len(mesh.faces)):
        return MeshMeasurements(
            out, VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT)
        )

    try:
        volume = _source_volume(mesh)

    except MemoryError:
        raise
    except Exception:
        # Keep independently obtained dimensions/count if only volume fails.
        logger.warning("mesh volume measurement failed", exc_info=True)
        volume = VolumeUnavailable(VolumeUnavailableCause.MEASUREMENT_FAILED)

    out["volume_mm3"] = volume_value(volume)
    return MeshMeasurements(out, volume)
