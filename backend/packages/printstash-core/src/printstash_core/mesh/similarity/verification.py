"""Geometric verification separates retrieval keys from evidence of equivalence.

Correspondences are demonstrated by positions and triangle incidence. PCA/ICP
are alignment hypotheses, never proof by themselves. Distances are estimates
from independent surface samples, with counts and seeds retained in evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations, product
from typing import TYPE_CHECKING, Any, Literal

from .fingerprint import GeometryError
from .geometry import (
    Surface,
    equivalent_triangles,
    measure_surface,
    prepare_surface,
    sample_surface,
)
from .point_neighbors import PointNeighbors
from .proximity import SurfaceProximity
from .time_budget import check_deadline
from .voxel import voxelize

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from .fingerprint import EdgeCounter
    from .proximity import IndexFactory

    FloatArray = NDArray[np.float64]

EvidenceClass = Literal[
    "identical_geometry",
    "rescaled",
    "mirrored",
    "rescaled_mirrored",
    "remeshed",
    "repaired",
    "similar_shape",
    "component_of",
    "plate_of",
]
VERIFICATION_VERSION = "surface-verification-v4"


@dataclass(frozen=True)
class Verification:
    evidence_class: EvidenceClass | None
    confidence: float
    scale_factor: float
    mirrored: bool
    mirror_ambiguous: bool
    exact_equivalence: bool
    transform: tuple[tuple[float, ...], ...]
    sampled_hausdorff: float
    sampled_chamfer: float
    voxel_iou: float | None
    convergence_error: float
    sample_points: int
    fit_seed: int = 154
    evaluation_seeds: tuple[int, int] = (15401, 15402)
    tolerance_relative: float = 1e-6
    version: str = VERIFICATION_VERSION
    distance_normalization: str = "pca_bbox_diagonal"
    sampled_hausdorff_mm: float = 0.0
    sampled_chamfer_mm: float = 0.0
    unavailable: tuple[tuple[str, str], ...] = ()
    sampled_surface_chamfer: float = 0.0
    sampled_surface_hausdorff: float = 0.0


def exact_classification(
    scale_factor: float, *, mirrored: bool, mirror_ambiguous: bool
) -> tuple[EvidenceClass, float]:
    """Classify a proven equivalence under its measured transformation."""
    if mirrored and mirror_ambiguous:
        return "remeshed", 0.99
    scaled = abs(scale_factor - 1) > 1e-6
    if mirrored:
        return ("rescaled_mirrored" if scaled else "mirrored"), 1.0
    return ("rescaled" if scaled else "identical_geometry"), 1.0


def approximate_match(
    *,
    voxel_iou: float | None,
    sampled_chamfer: float,
    sampled_hausdorff: float,
    sampled_surface_chamfer: float,
    sampled_surface_hausdorff: float,
) -> tuple[Literal["surface", "sampled"], float] | None:
    if voxel_iou is None or not 0.9 < voxel_iou <= 1:
        return None
    if (
        sampled_surface_chamfer < 0.004
        and sampled_surface_hausdorff < 0.025
        and voxel_iou >= 0.94
    ):
        return "surface", min(0.99, 0.8 + 0.19 * voxel_iou)
    if sampled_chamfer < 0.03 and sampled_hausdorff < 0.08:
        return "sampled", min(0.95, voxel_iou)
    return None


def verify_meshes(
    left_vertices: NDArray[Any],
    left_faces: NDArray[Any],
    right_vertices: NDArray[Any],
    right_faces: NDArray[Any],
    *,
    sample_points: int = 5000,
    partial: bool = False,
    proximity_index: IndexFactory | None = None,
    edge_counter: EdgeCounter | None = None,
    deadline: float | None = None,
) -> Verification:
    """Compare right to left; scale_factor is right-size / left-size.

    The returned homogeneous transform maps original right coordinates onto the
    left geometry. Partial samples can never establish exact equivalence.
    """
    import numpy as np

    if type(sample_points) is not int or not 256 <= sample_points <= 5000:
        raise GeometryError("invalid_sample_count")
    check_deadline(deadline)
    left, right = (
        prepare_surface(left_vertices, left_faces),
        prepare_surface(right_vertices, right_faces),
    )
    check_deadline(deadline)
    factor = right.radius / left.radius
    scale = 1 / factor
    diagonal = float(np.linalg.norm(np.ptp(left.vertices @ left.frame, axis=0)))
    tolerance = diagonal * 1e-6
    fit_a = sample_surface(left, 512, 154) / diagonal
    scaled_fit = sample_surface(right, 512, 154) * scale
    fit_b = scaled_fit / diagonal
    proposals = list(_proposals(left, right, scale))
    check_deadline(deadline)
    fit_index = PointNeighbors(fit_a[:128], deadline=deadline)
    # At most 145 hypotheses × 64 samples fit inside the 10,000-point query cap.
    hypotheses = np.asarray(proposals)
    fit_distances = fit_index.query(
        (fit_b[:64] @ hypotheses).reshape(-1, 3), deadline=deadline
    )[0].reshape(len(proposals), 64)
    ranked = sorted(
        (
            (
                float(fit_distances[index].mean()),
                index,
                rotation,
            )
            for index, rotation in enumerate(proposals)
        ),
        key=lambda item: (item[0], item[1]),
    )
    exact: dict[bool, FloatArray] = {}
    for _, _, rotation in ranked:
        check_deadline(deadline)
        reflected = bool(np.linalg.det(rotation) < 0)
        if (
            not partial
            and reflected not in exact
            and equivalent_triangles(
                left,
                right,
                rotation,
                scale,
                np.zeros(3),
                tolerance,
                deadline=deadline,
            )
        ):
            exact[reflected] = rotation
        if len(exact) == 2:
            break
    proximity_a = SurfaceProximity(
        left, deadline=deadline, index_factory=proximity_index
    )
    if exact:
        reflected = False if False in exact else True
        rotation = exact[reflected]
        offset, convergence = np.zeros(3), 0.0
    else:
        # Sample-to-sample ICP has a tessellation-dependent noise floor. Keep
        # original PCA hypotheses and refine against actual triangle surfaces.
        # This prevents moving a correctly aligned subdivision off its surface.
        aligned: dict[bool, tuple[float, FloatArray, FloatArray, float]] = {}
        for parity in (False, True):
            check_deadline(deadline)
            rotations = [
                r for _, _, r in ranked if bool(np.linalg.det(r) < 0) == parity
            ][:4]
            aligned[parity] = _surface_icp(
                proximity_a, scaled_fit, rotations, diagonal, deadline=deadline
            )
        reflected = aligned[True][0] < aligned[False][0] * 0.8
        _, rotation, offset, convergence = aligned[reflected]
    a = sample_surface(left, sample_points, 15401)
    b = sample_surface(right, sample_points, 15402) @ rotation * scale + offset
    distance_ab = PointNeighbors(b / diagonal, deadline=deadline).query(
        a / diagonal, deadline=deadline
    )[0]
    distance_ba = PointNeighbors(a / diagonal, deadline=deadline).query(
        b / diagonal, deadline=deadline
    )[0]
    hausdorff = float(max(distance_ab.max(), distance_ba.max()))
    chamfer = float((distance_ab.mean() + distance_ba.mean()) / 2)
    # Finish all queries against the left mesh before indexing the right.
    # Neither hierarchy needs to stay resident during metrics or voxelization.
    surface_ba = proximity_a.closest(b, deadline=deadline)[0] / diagonal
    del proximity_a
    proximity_b = SurfaceProximity(
        right, deadline=deadline, index_factory=proximity_index
    )
    surface_ab = (
        proximity_b.closest((a - offset) @ rotation.T / scale, deadline=deadline)[0]
        * scale
        / diagonal
    )
    del proximity_b
    surface_chamfer = float((surface_ab.mean() + surface_ba.mean()) / 2)
    surface_hausdorff = float(max(surface_ab.max(), surface_ba.max()))
    metrics_a = measure_surface(left, edge_counter=edge_counter)
    metrics_b = measure_surface(right, edge_counter=edge_counter)
    check_deadline(deadline)
    half_width = (
        float(
            max(
                np.linalg.norm(left.vertices, axis=1).max(),
                np.linalg.norm(
                    right.vertices @ rotation * scale + offset, axis=1
                ).max(),
            )
        )
        * 1.01
    )
    vox_a = None
    unavailable: list[tuple[str, str]] = []
    fill = metrics_a.watertight and metrics_b.watertight
    try:
        vox_a = voxelize(
            left.vertices,
            left.faces,
            half_width=half_width,
            fill=fill,
            deadline=deadline,
        )
        vox_b = voxelize(
            right.vertices @ rotation * scale + offset,
            right.faces,
            half_width=half_width,
            fill=fill,
            deadline=deadline,
        )
        union = int(np.count_nonzero(vox_a | vox_b))
        iou = float(np.count_nonzero(vox_a & vox_b) / union) if union else None
    except GeometryError as exc:
        if exc.code == "verification_time_limit":
            raise
        iou = None
        unavailable.append(("voxel_iou", exc.code))
    mirror_ambiguous = len(exact) == 2
    # A symmetric surface can have chiral triangle diagonals. An alternative
    # parity with indistinguishable occupied volume makes reflection history
    # ambiguous even when triangle incidence differs. This is uncertainty,
    # never a second exact-equivalence proof.
    if (
        exact
        and not mirror_ambiguous
        and fill
        and iou is not None
        and vox_a is not None
    ):
        alternatives = [
            r for _, _, r in ranked if bool(np.linalg.det(r) < 0) != reflected
        ][:8]
        for alternative in alternatives:
            check_deadline(deadline)
            try:
                other = voxelize(
                    right.vertices @ alternative * scale,
                    right.faces,
                    half_width=half_width,
                    deadline=deadline,
                )
            except GeometryError as exc:
                if exc.code == "verification_time_limit":
                    raise
                if ("mirror_ambiguity", exc.code) not in unavailable:
                    unavailable.append(("mirror_ambiguity", exc.code))
                continue
            other_union = int(np.count_nonzero(vox_a | other))
            if other_union and np.count_nonzero(vox_a & other) / other_union >= 0.999:
                mirror_ambiguous = True
                break
    evidence: EvidenceClass | None = None
    confidence = 0.0
    if exact:
        evidence, confidence = exact_classification(
            factor, mirrored=reflected, mirror_ambiguous=mirror_ambiguous
        )
    elif match := approximate_match(
        voxel_iou=iou,
        sampled_chamfer=chamfer,
        sampled_hausdorff=hausdorff,
        sampled_surface_chamfer=surface_chamfer,
        sampled_surface_hausdorff=surface_hausdorff,
    ):
        metric, confidence = match
        if metric == "sampled":
            evidence = "similar_shape"
        elif (
            metrics_a.watertight != metrics_b.watertight
            or metrics_a.euler_characteristic != metrics_b.euler_characteristic
        ):
            evidence = "repaired"
        elif metrics_a.face_count != metrics_b.face_count:
            evidence = "remeshed"
        else:
            evidence = "similar_shape"
    transform = np.eye(4)
    transform[:3, :3] = rotation.T * scale
    transform[:3, 3] = left.centroid + offset - right.centroid @ rotation * scale
    check_deadline(deadline)
    return Verification(
        evidence,
        confidence,
        factor,
        reflected,
        mirror_ambiguous,
        bool(exact),
        tuple(tuple(float(x) for x in row) for row in transform),
        hausdorff,
        chamfer,
        iou,
        convergence,
        sample_points,
        sampled_hausdorff_mm=hausdorff * diagonal,
        sampled_chamfer_mm=chamfer * diagonal,
        unavailable=tuple(unavailable),
        sampled_surface_chamfer=surface_chamfer,
        sampled_surface_hausdorff=surface_hausdorff,
    )


def _proposals(left: Surface, right: Surface, scale: float):
    import numpy as np

    # Exports commonly change only the origin or units. Float32 STL rounding
    # perturbs PCA axes slightly; the unchanged axes are a useful independent
    # hypothesis. Full vertex/triangle correspondence still has to prove it.
    yield np.eye(3)
    for permutation in permutations(range(3)):
        for signs in product((-1, 1), repeat=3):
            yield right.frame @ (np.eye(3)[:, permutation] * signs) @ left.frame.T
    # Congruent triangle frames handle degenerate PCA (e.g. a rotated cube).
    # Matching lengths propose correspondences; equivalent_triangles verifies
    # the complete mesh before any exact Evidence Class is emitted.
    a = left.vertices[left.faces[int(np.argmax(left.areas))]]
    wanted = np.sort(np.linalg.norm(a - np.roll(a, 1, axis=0), axis=1))
    triangles = right.vertices[right.faces] * scale
    lengths = np.sort(
        np.linalg.norm(triangles - np.roll(triangles, 1, axis=1), axis=2), axis=1
    )
    eligible = np.flatnonzero(
        np.all(np.abs(lengths - wanted) < left.radius * 1e-6, axis=1)
    )[:8]
    frame_a = _triangle_frame(a)
    for index in eligible:
        for order in permutations(range(3)):
            frame_b = _triangle_frame(triangles[index, list(order)])
            for sign in (1, -1):
                yield frame_b @ np.diag([1, 1, sign]) @ frame_a.T


def _triangle_frame(triangle: FloatArray) -> FloatArray:
    import numpy as np

    x = triangle[1] - triangle[0]
    x /= np.linalg.norm(x)
    z = np.cross(x, triangle[2] - triangle[0])
    z /= np.linalg.norm(z)
    return np.column_stack((x, np.cross(z, x), z))


def _surface_icp(
    proximity: SurfaceProximity,
    points: FloatArray,
    starts: list[FloatArray],
    diagonal: float,
    *,
    deadline: float | None = None,
) -> tuple[float, FloatArray, FloatArray, float]:
    import numpy as np

    rotation = min(
        starts,
        key=lambda r: float(
            proximity.closest(points[:256] @ r, deadline=deadline)[0].mean()
        ),
    )
    r, offset = rotation.copy(), np.zeros(3)
    distances, target = proximity.closest(points @ r, deadline=deadline)
    best = (float(distances.mean()) / diagonal, r.copy(), offset.copy(), 0.0)
    for _ in range(8):
        check_deadline(deadline)
        moved = points @ r + offset
        center_a, center_b = moved.mean(axis=0), target.mean(axis=0)
        u, _, vt = np.linalg.svd((moved - center_a).T @ (target - center_b))
        correction = u @ np.diag([1, 1, np.linalg.det(u @ vt)]) @ vt
        r = r @ correction
        offset = (offset - center_a) @ correction + center_b
        distances, target = proximity.closest(points @ r + offset, deadline=deadline)
        error = float(distances.mean()) / diagonal
        if error >= best[0] - 1e-9:
            break
        best = (error, r.copy(), offset.copy(), error)
    return best
