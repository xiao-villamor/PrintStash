"""Deterministic retrieval evidence from already-loaded triangle arrays.

Only NumPy is needed, imported at the operation boundary. The caller owns file
validation, unit conversion, content leases and the shared compute budget. This
first T0 increment is deliberately partial: absent descriptors have reasons,
and no score, Evidence Class or equivalence claim is produced here.

Keys enumerate proper PCA sign choices after sorting eigenvalues (which fixes
axis permutations for separated eigenvalues). Repeated eigenvalues suppress
keys: choosing an arbitrary frame for a symmetric shape would invent stability.
Quantization can collide and can split nearby surfaces at either grid boundary;
every retrieved pair still needs independent geometric verification.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from .budgets import MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES
from .surface import Surface, center_surface

if TYPE_CHECKING:
    from collections.abc import Callable

    import numpy as np
    from numpy.typing import NDArray

    FloatArray = NDArray[np.float64]
    IntArray = NDArray[np.int64]

# Includes cleanup, surface PCA, both grids, serialization and D2 recipe.
# This is not a calibrated classifier version. Never silently replace its golden.
ALGORITHM_VERSION = "geometry-t0-v1"
_GRID_RELATIVE = 1e-4
_PCA_GAP_RELATIVE = 1e-6
_AREA_RELATIVE = 1e-14
_D2_PAIRS = 8192
_D2_BINS = 64


class GeometryError(ValueError):
    """Stable code without source paths, filenames or raw coordinates."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class FingerprintBudget:
    """Caps checked before allocating analysis copies; callers may lower them.

    O(vertices + faces + sample pairs) memory; no all-pairs distance matrix.
    These caps do not replace the application's cgroup-aware admission control.
    """

    max_vertices: int = MAX_ANALYSIS_VERTICES
    max_faces: int = MAX_ANALYSIS_FACES


_DEFAULT_BUDGET = FingerprintBudget()


@dataclass(frozen=True)
class CanonicalKeys:
    """Four keys per scale group: oriented base/offset, unoriented base/offset.

    Winding-insensitive means triangle vertex order is ignored, not that
    reflections are rotations. Physical keys include an absolute scale token.
    """

    physical: tuple[str, ...]
    normalized: tuple[str, ...]


@dataclass(frozen=True)
class SurfaceMetrics:
    vertex_count: int
    face_count: int
    euler_characteristic: int
    watertight: bool
    winding_consistent: bool
    surface_area: float
    bbox_dimensions: tuple[float, ...]
    volume: float | None
    volume_reason: str | None
    area_volume_ratio: float | None
    surface_eigenvalue_ratios: tuple[float, ...]


@dataclass(frozen=True)
class D2Descriptor:
    histogram: tuple[float, ...]
    mean_distance: float
    seed: int
    sample_pairs: int = _D2_PAIRS
    # Equal bins over [0, 4); the last bin also contains the overflow tail.
    histogram_range: tuple[float, float] = (0.0, 4.0)


@dataclass(frozen=True)
class MeshFingerprint:
    algorithm_version: str
    numpy_version: str
    keys: CanonicalKeys | None
    ambiguous_frame: bool
    metrics: SurfaceMetrics
    d2: D2Descriptor
    unavailable: tuple[tuple[str, str], ...]
    state: Literal["partial"] = "partial"


@dataclass(frozen=True)
class SampleMesh:
    """Oriented positions and exact face order shared by sampling and views."""

    vertices: FloatArray
    faces: IntArray

    def triangles(self) -> FloatArray:
        return self.vertices[self.faces]


if TYPE_CHECKING:
    # One invocation owns the grid scratch across frames. The portable
    # recipe supplies the grid step, version and exact physical scale token.
    CanonicalKernel = Callable[
        [FloatArray, IntArray, float, bytes, bytes],
        tuple[CanonicalKeys, SampleMesh, int],
    ]
    # Distinct undirected edges, watertightness and winding consistency.
    EdgeCounter = Callable[[IntArray, int], tuple[int, bool, bool]]


@dataclass(frozen=True)
class MeshAnalysis:
    """Transient inputs for additional descriptors. Only the fingerprint persists."""

    fingerprint: MeshFingerprint
    surface: Surface
    canonical_mesh: SampleMesh | None


def fingerprint_mesh(
    vertices: NDArray[Any],
    faces: NDArray[Any],
    *,
    budget: FingerprintBudget = _DEFAULT_BUDGET,
) -> MeshFingerprint:
    """Analyze a mesh copy in caller-supplied physical units.

    Raises GeometryError for invalid, degenerate or over-budget input. Flat
    surfaces remain useful; volume is absent unless topology and orientation
    support it. Even a closed, oriented mesh is not checked for self-intersection,
    so its volume is only a retrieval descriptor, not proof of a valid solid.
    """
    return analyze_mesh(vertices, faces, budget=budget).fingerprint


def analyze_mesh(
    vertices: NDArray[Any],
    faces: NDArray[Any],
    *,
    budget: FingerprintBudget = _DEFAULT_BUDGET,
    canonical_kernel: CanonicalKernel | None = None,
    edge_counter: EdgeCounter | None = None,
) -> MeshAnalysis:
    """Compute keys and retain the exact surface and view order used by D2."""
    import numpy as np

    vertices, faces = np.asarray(vertices), np.asarray(faces)
    validate_mesh_arrays(vertices, faces, budget)
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            return _fingerprint(vertices, faces, canonical_kernel, edge_counter)
    except (FloatingPointError, np.linalg.LinAlgError) as exc:
        raise GeometryError("numeric_range") from exc


def validate_mesh_arrays(
    vertices: NDArray[Any], faces: NDArray[Any], budget: FingerprintBudget
) -> None:
    import numpy as np

    for limit, ceiling in (
        (budget.max_vertices, MAX_ANALYSIS_VERTICES),
        (budget.max_faces, MAX_ANALYSIS_FACES),
    ):
        if type(limit) is not int or not 1 <= limit <= ceiling:
            raise GeometryError("invalid_budget")
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in "fiu":
        raise GeometryError("invalid_vertices")
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in "iu":
        raise GeometryError("invalid_faces")
    if len(vertices) > budget.max_vertices or len(faces) > budget.max_faces:
        raise GeometryError("resource_limit")
    if not np.isfinite(vertices).all():
        raise GeometryError("nonfinite_geometry")
    if len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)):
        raise GeometryError("invalid_faces")
    if not len(faces):
        raise GeometryError("degenerate_surface")


def _unique_rows(values: NDArray[Any]) -> tuple[NDArray[Any], IntArray]:
    """Lexicographically weld finite rows without NumPy's structured-array sort.

    Geometry is validated before this seam. Sorting the numeric columns directly
    avoids a Python-comparator-like structured sort for millions of STL corners.
    The returned row order and inverse mapping match np.unique(axis=0).
    """
    import numpy as np

    order = np.lexsort(values.T[::-1])
    ordered = values[order]
    first = np.r_[True, np.any(ordered[1:] != ordered[:-1], axis=1)]
    inverse = np.empty(len(order), dtype=np.int64)
    inverse[order] = np.cumsum(first) - 1
    return ordered[first], inverse


def _weld_referenced(
    vertices: NDArray[Any], faces: NDArray[Any]
) -> tuple[FloatArray, IntArray]:
    import numpy as np

    # For a sparse selection the remap must scale with the referenced
    # corners, even if the source retains millions of unused vertices.
    if len(vertices) > 3 * faces.size:
        used, inverse = np.unique(faces, return_inverse=True)
        verts, welded = _unique_rows(vertices[used].astype(np.float64, copy=False))
        return verts, welded[inverse].reshape(-1, 3)

    # Validated indices are bounded by the vertex budget. Mark and scatter
    # directly instead of sorting all three corners of every face for an inverse.
    used = np.zeros(len(vertices), dtype=np.bool_)
    used[faces] = True
    verts, welded = _unique_rows(vertices[used].astype(np.float64, copy=False))
    remap = np.empty(len(vertices), dtype=np.int64)
    remap[used] = welded
    return verts, remap[faces]


def _unique_faces(tris: IntArray) -> IntArray:
    import numpy as np

    # Compare both windings for duplicates, keeping the lexically first
    # rotation. Equal unoriented keys stay in that order under stable lexsort.
    tris = np.take_along_axis(
        tris, (tris.argmin(axis=1)[:, None] + np.arange(3)) % 3, axis=1
    )
    tris = tris[np.lexsort(tris.T[::-1])]
    unoriented = np.sort(tris, axis=1)
    order = np.lexsort(unoriented.T[::-1])
    ordered = unoriented[order]
    duplicate = np.all(ordered[1:] == ordered[:-1], axis=1)
    if not duplicate.any():
        return tris
    keep = np.ones(len(tris), dtype=np.bool_)
    keep[order[1:][duplicate]] = False
    return tris[keep]


def clean_mesh(
    vertices: NDArray[Any], faces: NDArray[Any]
) -> tuple[FloatArray, IntArray, FloatArray]:
    """Weld a validated mesh, retaining its translation even if a face collapses."""
    import numpy as np

    verts, tris = _weld_referenced(vertices, faces)
    tris = _unique_faces(tris)
    # The first welded position is the smallest referenced point. An unused
    # coordinate cannot change the origin, area tolerance or any descriptor.
    origin = verts[0].copy()
    verts -= origin
    tri = verts[tris]
    twice_area = np.linalg.norm(
        np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1
    )
    diagonal_squared = float(np.sum(np.ptp(verts, axis=0) ** 2))
    tris = tris[twice_area > diagonal_squared * _AREA_RELATIVE]
    if not len(tris):
        raise GeometryError("degenerate_surface")
    used = np.zeros(len(verts), dtype=np.bool_)
    used[tris] = True
    if used.all():
        return verts, tris, origin
    remap = np.cumsum(used, dtype=np.int64) - 1
    return verts[used], remap[tris], origin


def _fingerprint(
    vertices: NDArray[Any],
    faces: NDArray[Any],
    canonical_kernel: CanonicalKernel | None,
    edge_counter: EdgeCounter | None,
) -> MeshAnalysis:
    import numpy as np

    surface, eigenvalues = center_surface(*clean_mesh(vertices, faces))
    verts, tris = surface.vertices, surface.faces
    area = float(surface.areas.sum())
    ambiguous = bool(
        np.any(np.diff(eigenvalues) <= eigenvalues[-1] * _PCA_GAP_RELATIVE)
    )
    oriented = verts @ surface.frame
    diagonal = float(np.linalg.norm(np.ptp(oriented, axis=0)))

    keys: CanonicalKeys | None = None
    unavailable = [
        ("sh", "uncalibrated_basis"),
        ("view_hashes", "not_implemented"),
        ("convex_hull_ratio", "not_implemented"),
        ("volumetric_inertia", "not_implemented"),
        ("components", "not_implemented"),
    ]
    if ambiguous:
        unavailable.append(("canonical_keys", "ambiguous_frame"))
        # Eigenvalue ratios and normalized areas are content-derived invariants,
        # including when no orientation can be chosen reliably.
        weights = surface.areas / area
        seed_data = (
            np.round(np.r_[eigenvalues / eigenvalues[-1], np.sort(weights)], 6)
            .astype("<f8")
            .tobytes()
        )
        seed = _sampling_seed(seed_data)
        del seed_data
        sample = SampleMesh(verts / diagonal, tris)
    else:
        keys, sample, seed = _canonical_geometry_keys(
            oriented / diagonal, tris, diagonal, kernel=canonical_kernel
        )

    del oriented
    d2 = _d2(sample, seed, diagonal)
    metrics = measure_triangles(
        verts, tris, area, diagonal, eigenvalues, edge_counter=edge_counter
    )
    fingerprint = MeshFingerprint(
        ALGORITHM_VERSION,
        np.__version__,
        keys,
        ambiguous,
        metrics,
        d2,
        tuple(unavailable),
    )
    # With an ambiguous frame D2 samples unrotated triangles. Views must
    # still use the PCA projection, so they cannot reuse those samples.
    return MeshAnalysis(fingerprint, surface, None if ambiguous else sample)


def _edge_counts(tris: IntArray) -> tuple[int, bool, bool]:
    """Release the portable edge arrays before expanding triangles for volume."""
    import numpy as np

    edges = tris[:, ((0, 1), (1, 2), (2, 0))].reshape((-1, 2))
    unique_edges, inverse = _unique_rows(np.sort(edges, axis=1))
    counts = np.bincount(inverse)
    watertight = bool(np.all(counts == 2))
    direction_sums = np.bincount(
        inverse, weights=np.where(edges[:, 0] < edges[:, 1], 1, -1)
    )
    winding_consistent = bool(
        np.all(direction_sums[counts == 2] == 0) and np.all(counts <= 2)
    )
    return len(unique_edges), watertight, winding_consistent


def measure_triangles(
    verts: FloatArray,
    tris: IntArray,
    area: float,
    diagonal: float,
    eigenvalues: FloatArray,
    *,
    edge_counter: EdgeCounter | None = None,
) -> SurfaceMetrics:
    """Share topology and physical measurements across retrieval and verification.

    A boundary edge keeps a surface open. Only paired edges constrain winding,
    and an edge shared by three or more faces invalidates both flags.
    """
    import numpy as np

    edges, watertight, winding_consistent = (
        _edge_counts(tris) if edge_counter is None else edge_counter(tris, len(verts))
    )
    volume: float | None = None
    volume_reason: str | None = None
    if not watertight:
        volume_reason = "not_watertight"
    elif not winding_consistent:
        volume_reason = "inconsistent_winding"
    else:
        tri = verts[tris]
        estimate = abs(
            float(
                np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()
                / 6
            )
        )
        if estimate <= diagonal**3 * _AREA_RELATIVE:
            volume_reason = "degenerate_volume"
        else:
            volume = estimate
    return SurfaceMetrics(
        vertex_count=len(verts),
        face_count=len(tris),
        euler_characteristic=len(verts) - edges + len(tris),
        watertight=watertight,
        winding_consistent=winding_consistent,
        surface_area=area,
        bbox_dimensions=tuple(float(x) for x in np.ptp(verts, axis=0)),
        volume=volume,
        volume_reason=volume_reason,
        area_volume_ratio=area**1.5 / volume if volume is not None else None,
        surface_eigenvalue_ratios=tuple(
            float(x) for x in eigenvalues / eigenvalues[-1]
        ),
    )


def _grid_keys(quantized: IntArray) -> IntArray:
    """Map quantized positions to exact lexicographic keys.

    The normalized mesh has a unit diagonal. Each axis therefore spans at most
    10,001 grid steps including rounding. With a larger radix, signed x/y/z
    keys sort exactly like the triples and preserve ties without welding again.
    """
    radix = int(1 / _GRID_RELATIVE) + 2
    x, y, z = quantized.T
    return (x * radix + y) * radix + z


def _ordered_faces(ids: IntArray, faces: IntArray, *, insensitive: bool) -> IntArray:
    """Order by grid cells but keep the exact vertex indices for sampling."""
    import numpy as np

    if insensitive:
        corners = np.argsort(ids, axis=1, kind="stable")
    else:
        corners = (ids.argmin(axis=1)[:, None] + np.arange(3)) % 3
    ordered = np.take_along_axis(ids, corners, axis=1)
    order = np.lexsort(ordered.T[::-1])
    return np.take_along_axis(faces, corners, axis=1)[order]


def canonical_geometry_keys(
    vertices: FloatArray, faces: IntArray, diagonal: float
) -> tuple[CanonicalKeys, FloatArray, bytes]:
    """Return the expanded sample for callers of the array interface."""
    keys, mesh, seed_data = _canonical_rows(vertices, faces, _scale_token(diagonal))
    return keys, mesh.triangles(), seed_data


def _scale_token(diagonal: float) -> bytes:
    # Six significant digits tolerate common ASCII STL precision without
    # dropping scale. This is a retrieval key, not an equality tolerance.
    return format(diagonal, ".6g").encode("ascii")


def _sampling_seed(data: bytes) -> int:
    return int.from_bytes(hashlib.sha256(data).digest()[:8], "little")


def _canonical_geometry_keys(
    vertices: FloatArray,
    faces: IntArray,
    diagonal: float,
    *,
    kernel: CanonicalKernel | None,
) -> tuple[CanonicalKeys, SampleMesh, int]:
    scale = _scale_token(diagonal)
    if kernel is not None:
        return kernel(
            vertices, faces, _GRID_RELATIVE, ALGORITHM_VERSION.encode("ascii"), scale
        )
    keys, mesh, data = _canonical_rows(vertices, faces, scale)
    return keys, mesh, _sampling_seed(data)


def _canonical_rows(
    vertices: FloatArray, faces: IntArray, scale: bytes
) -> tuple[CanonicalKeys, SampleMesh, bytes]:
    import numpy as np

    physical: list[list[str]] = [[], [], [], []]
    normalized: list[list[str]] = [[], [], [], []]
    sample_data: bytes | None = None
    sample: SampleMesh | None = None
    for signs in ((1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)):
        oriented = vertices * signs
        for offset in (0.0, 0.5):
            quantized = np.floor(oriented / _GRID_RELATIVE + offset).astype("<i8")
            ids = _grid_keys(quantized)[faces]
            for insensitive in (False, True):
                ordered = _ordered_faces(ids, faces, insensitive=insensitive)
                slot = 2 * int(insensitive) + int(offset != 0)
                prefix = f"{ALGORITHM_VERSION}:{slot}:".encode("ascii")
                normalized_hash = hashlib.sha256(prefix)
                physical_hash = hashlib.sha256(prefix + scale + b":")
                # Only the base unoriented slot needs a bytewise comparison
                # for D2. Stream all other rows in bounded, contiguous chunks.
                if insensitive and offset == 0:
                    data = quantized[ordered].tobytes()
                    normalized_hash.update(data)
                    physical_hash.update(data)
                    if sample_data is None or data < sample_data:
                        sample_data = data
                        sample = SampleMesh(oriented, ordered)
                    del data
                else:
                    for start in range(0, len(ordered), 16_384):
                        block = quantized[ordered[start : start + 16_384]]
                        normalized_hash.update(block)
                        physical_hash.update(block)
                normalized[slot].append(normalized_hash.hexdigest())
                physical[slot].append(physical_hash.hexdigest())
    assert sample_data is not None and sample is not None
    return (
        CanonicalKeys(
            tuple(min(x) for x in physical), tuple(min(x) for x in normalized)
        ),
        sample,
        sample_data,
    )


def canonical_sample_triangles(vertices: FloatArray, faces: IntArray) -> FloatArray:
    """Return the canonical view frame as an expanded triangle array."""
    return canonical_sample_mesh(vertices, faces).triangles()


def canonical_sample_mesh(vertices: FloatArray, faces: IntArray) -> SampleMesh:
    """Choose the canonical view frame without computing the retrieval hashes."""
    import numpy as np

    chosen: bytes | None = None
    sample: SampleMesh | None = None
    for signs in ((1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)):
        oriented = vertices * signs
        quantized = np.floor(oriented / _GRID_RELATIVE).astype("<i8")
        ordered = _ordered_faces(_grid_keys(quantized)[faces], faces, insensitive=True)
        data = quantized[ordered].tobytes()
        if chosen is None or data < chosen:
            chosen = data
            sample = SampleMesh(oriented, ordered)
    assert sample is not None
    return sample


def _d2(mesh: SampleMesh, seed: int, diagonal: float) -> D2Descriptor:
    import numpy as np

    # Keep one scalar per face. The CDF must still be accumulated globally
    # in the canonical order, with exactly the original normalized weights.
    areas = np.empty(len(mesh.faces), dtype=np.float64)
    block_size = 32_768
    for start in range(0, len(mesh.faces), block_size):
        block = slice(start, start + block_size)
        triangles = mesh.vertices[mesh.faces[block]]
        areas[block] = np.linalg.norm(
            np.cross(
                triangles[:, 1] - triangles[:, 0],
                triangles[:, 2] - triangles[:, 0],
            ),
            axis=1,
        )
        del triangles
    cdf = np.cumsum(areas / areas.sum())
    cdf[-1] = 1.0
    rng = np.random.Generator(np.random.PCG64(seed))
    selected = mesh.vertices[
        mesh.faces[np.searchsorted(cdf, rng.random(_D2_PAIRS * 2))]
    ]
    uv = rng.random((_D2_PAIRS * 2, 2))
    root = np.sqrt(uv[:, 0])
    weights = np.asarray(
        np.column_stack((1 - root, root * (1 - uv[:, 1]), root * uv[:, 1])),
        dtype=np.float64,
    )
    points = np.einsum("fi,fij->fj", weights, selected)
    distances = np.linalg.norm(points[:_D2_PAIRS] - points[_D2_PAIRS:], axis=1)
    mean = float(distances.mean())
    bins = np.minimum(
        (distances / mean * (_D2_BINS / 4)).astype(np.int64), _D2_BINS - 1
    )
    histogram = np.bincount(bins, minlength=_D2_BINS) / _D2_PAIRS
    return D2Descriptor(tuple(float(x) for x in histogram), mean * diagonal, seed)
