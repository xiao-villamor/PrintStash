"""Area-weighted frames for cleaned meshes in their physical units."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    FloatArray = NDArray[np.float64]
    IntArray = NDArray[np.int64]


@dataclass(frozen=True)
class Surface:
    vertices: FloatArray
    faces: IntArray
    areas: FloatArray
    centroid: FloatArray
    frame: FloatArray
    eigenvalues: FloatArray
    radius: float


def center_surface(
    verts: FloatArray, tris: IntArray, origin: FloatArray
) -> tuple[Surface, FloatArray]:
    """Center the owned analysis copy and retain the original PCA spectrum.

    The fingerprint recipe consumes raw eigenvalues, including tiny negative
    roundoff. Verification and cloud sampling expect a nonnegative spectrum.
    """
    import numpy as np

    triangles = verts[tris]
    areas = (
        np.linalg.norm(
            np.cross(
                triangles[:, 1] - triangles[:, 0],
                triangles[:, 2] - triangles[:, 0],
            ),
            axis=1,
        )
        / 2
    )
    weights = areas / areas.sum()
    center = np.sum(triangles.mean(axis=1) * weights[:, None], axis=0)
    verts -= center
    triangles = verts[tris]
    # Exact area-weighted second moment. Vertex PCA would overweight
    # densely tessellated patches of the same surface.
    sums = triangles.sum(axis=1)
    moment = (
        np.einsum("fvi,fvj,f->ij", triangles, triangles, weights)
        + np.einsum("fi,fj,f->ij", sums, sums, weights)
    ) / 12
    eigenvalues, frame = np.linalg.eigh(moment)
    frame[:, 0] *= np.linalg.det(frame)
    surface = Surface(
        verts,
        tris,
        areas,
        origin + center,
        frame,
        np.maximum(eigenvalues, 0),
        float(np.sqrt(np.trace(moment))),
    )
    return surface, eigenvalues
