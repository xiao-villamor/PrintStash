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
    from printstash_core.mesh.similarity.components import MeshResource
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

    kernel = getattr(native_render.kernels(), "volume_terms", None)
    if (
        kernel is not None
        and vertices.dtype == np.float64
        and faces.dtype == origins.dtype == np.int64
        and all(
            x.flags.c_contiguous and x.flags.aligned for x in (vertices, faces, origins)
        )
    ):
        terms = np.frombuffer(kernel(vertices, faces, origins), np.float64)
        return float(np.sum(terms) / 6.0)

    triangles = vertices[faces]
    triangles -= vertices[origins][:, None, :]
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    cross_x = (b[:, 1] - a[:, 1]) * (c[:, 2] - b[:, 2]) - (b[:, 2] - a[:, 2]) * (
        c[:, 1] - b[:, 1]
    )
    return float(np.sum(cross_x * (a[:, 0] + b[:, 0] + c[:, 0])) / 6.0)


def indexed_volume_roots(mesh: MeshResource) -> NDArray[np.int64] | None:
    """Prove indexed closure and get the first face in each component.

    An unresolved resource needs the existing whole-scene topology rules.
    Older extensions also leave that decision to Trimesh.
    """
    import numpy as np

    kernel = getattr(native_render.kernels(), "indexed_volume_roots", None)
    if kernel is None:
        return None
    faces = np.asarray(mesh.faces)
    if (
        mesh.vertices.dtype != np.float64
        or faces.dtype != np.int64
        or not faces.flags.c_contiguous
        or not faces.flags.aligned
    ):
        return None
    result = kernel(faces, len(mesh.vertices))
    return None if result is None else np.frombuffer(result, np.int64)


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
    if not math.isfinite(total):
        return VolumeUnavailable(VolumeUnavailableCause.NONFINITE_INTEGRAL)
    return total


def _volume_from_closed_mesh(mesh: Trimesh) -> VolumeMeasured | VolumeUnavailable:
    integral = signed_mesh_integral(mesh)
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
        measured = mesh
        if _has_sequential_facets(measured) or not measured.is_watertight:
            # STL stores independent facet vertices. A measurement copy welds
            # them without repairing winding or changing source buffers.
            measured = mesh.copy()
            measured.merge_vertices()
        if not measured.is_watertight:
            volume = VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT)
        elif not measured.is_winding_consistent:
            volume = VolumeUnavailable(VolumeUnavailableCause.INCONSISTENT_WINDING)
        else:
            volume = _volume_from_closed_mesh(measured)
    except MemoryError:
        raise
    except Exception:
        # Keep independently obtained dimensions/count if only volume fails.
        logger.warning("mesh volume measurement failed", exc_info=True)
        volume = VolumeUnavailable(VolumeUnavailableCause.MEASUREMENT_FAILED)

    out["volume_mm3"] = volume_value(volume)
    return MeshMeasurements(out, volume)
