"""Owned relative render positions with repeatable, bounded triangle chunks.

Scene preparation retains unique source geometry and affine placements. The
renderer still needs O(expanded referenced vertices) float32 positions for global
normal welding and projection; it never builds a placed float64 source mesh or
an entire placed triangle array. No parser or Trimesh dependency belongs here.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .bounds import coordinate_bounds
from .similarity.components import ExpandedScene, expand_scene
from .similarity.fingerprint import GeometryError

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    FloatArray = NDArray[np.float64]
    RenderPositions = NDArray[np.float32]
    IntArray = NDArray[np.int64]

_POINT_CHUNK_SIZE = 64_000
_CORNER_PAIR_BUDGET = 256_000
_CREASE_COSINE = math.cos(math.radians(30))
_COPLANAR_COSINE = 1.0 - 1e-6


class RenderableMesh(Protocol):
    """Source arrays required by the existing structural mesh entry point."""

    @property
    def vertices(self) -> FloatArray: ...

    @property
    def faces(self) -> IntArray | None: ...


@dataclass(frozen=True)
class MeshRenderInput:
    mesh: RenderableMesh | None


@dataclass(frozen=True)
class SceneRenderInput:
    scene: ExpandedScene


@dataclass(frozen=True)
class PreparedRenderGeometry:
    vertices: RenderPositions
    face_count: int
    face_chunks: Callable[[int], Iterator[IntArray]]


def prepare_mesh(mesh: RenderableMesh | None) -> PreparedRenderGeometry | None:
    """Preserve the structural mesh API while framing referenced vertices only."""
    import numpy as np

    if (
        mesh is None
        or len(mesh.vertices) == 0
        or mesh.faces is None
        or len(mesh.faces) == 0
    ):
        return None
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces)
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in "iu":
        raise ValueError("invalid triangle indices")
    if faces.min() < 0 or faces.max() >= len(vertices):
        raise ValueError("triangle index outside vertex array")
    faces = faces.astype(np.int64, copy=True)
    faces.flags.writeable = False
    referenced = np.zeros(len(vertices), dtype=bool)
    referenced[faces] = True
    remap = None
    if not referenced.all():
        remap = np.cumsum(referenced, dtype=np.int64) - 1
        vertices = vertices[referenced]
    lower, upper = coordinate_bounds(vertices)
    center = (upper + lower) * 0.5
    relative = (vertices - center).astype(np.float32)

    def chunks(size: int) -> Iterator[IntArray]:
        _validate_chunk(size)
        for start in range(0, len(faces), size):
            selected = faces[start : start + size]
            output = remap[selected] if remap is not None else selected
            output.flags.writeable = False
            yield output

    relative.flags.writeable = False
    return PreparedRenderGeometry(relative, len(faces), chunks)


def prepare_scene(scene: ExpandedScene) -> PreparedRenderGeometry:
    """Admit first, center in float64, then prepare render positions only."""
    import numpy as np

    scene = expand_scene(scene.resources, scene.instances)
    by_id = {resource.resource_id: resource for resource in scene.resources}
    points: dict[str, FloatArray] = {}
    remaps: dict[str, IntArray] = {}
    owned_faces: dict[str, IntArray] = {}
    for resource in scene.resources:
        referenced = np.zeros(len(resource.vertices), dtype=bool)
        referenced[resource.faces] = True
        points[resource.resource_id] = resource.vertices[referenced]
        faces = resource.faces.copy()
        faces.flags.writeable = False
        owned_faces[resource.resource_id] = faces
        # Only referenced indices can appear in admitted faces. Unused entries
        # in this source-to-render index map are never read.
        remaps[resource.resource_id] = np.cumsum(referenced, dtype=np.int64) - 1

    minimum = np.full(3, np.inf)
    maximum = np.full(3, -np.inf)
    vertex_count = face_count = 0
    try:
        with np.errstate(over="raise", invalid="raise"):
            for instance in scene.instances:
                source = points[instance.resource_id]
                vertex_count += len(source)
                face_count += len(by_id[instance.resource_id].faces)
                for start in range(0, len(source), _POINT_CHUNK_SIZE):
                    placed = (
                        source[start : start + _POINT_CHUNK_SIZE]
                        @ instance.transform[:3, :3].T
                        + instance.transform[:3, 3]
                    )
                    lower, upper = coordinate_bounds(placed)
                    minimum = np.minimum(minimum, lower)
                    maximum = np.maximum(maximum, upper)
            center = (minimum + maximum) * 0.5
            vertices = np.empty((vertex_count, 3), dtype=np.float32)
            layout: list[tuple[IntArray, IntArray, int]] = []
            offset = 0
            for instance in scene.instances:
                source = points[instance.resource_id]
                transform = instance.transform
                for start in range(0, len(source), _POINT_CHUNK_SIZE):
                    placed = (
                        source[start : start + _POINT_CHUNK_SIZE] @ transform[:3, :3].T
                        + transform[:3, 3]
                    )
                    vertices[offset + start : offset + start + len(placed)] = (
                        placed - center
                    ).astype(np.float32)
                resource = by_id[instance.resource_id]
                winding = (
                    owned_faces[resource.resource_id][:, ::-1]
                    if np.linalg.slogdet(transform[:3, :3])[0] < 0
                    else owned_faces[resource.resource_id]
                )
                layout.append((winding, remaps[instance.resource_id], offset))
                offset += len(source)
            if not np.isfinite(vertices).all():
                raise GeometryError("numeric_range")
    except (FloatingPointError, np.linalg.LinAlgError) as exc:
        raise GeometryError("numeric_range") from exc

    def chunks(size: int) -> Iterator[IntArray]:
        _validate_chunk(size)
        placement = source_offset = emitted = 0
        while emitted < face_count:
            count = min(size, face_count - emitted)
            output = np.empty((count, 3), dtype=np.int64)
            target = 0
            while target < count:
                faces, remap, vertex_offset = layout[placement]
                take = min(count - target, len(faces) - source_offset)
                np.add(
                    remap[faces[source_offset : source_offset + take]],
                    vertex_offset,
                    out=output[target : target + take],
                )
                target += take
                source_offset += take
                if source_offset == len(faces):
                    placement += 1
                    source_offset = 0
            emitted += count
            output.flags.writeable = False
            yield output

    vertices.flags.writeable = False
    return PreparedRenderGeometry(vertices, face_count, chunks)


def _validate_chunk(size: int) -> None:
    if type(size) is not int or size < 1:
        raise ValueError("invalid_render_chunk")


@dataclass(frozen=True)
class PreparedRender(PreparedRenderGeometry):
    """Owned camera-independent positions, identities and angle-weighted normals.

    Scene face storage is proportional to unique source resources; expanded
    positions and face-corner normals remain whole. Iterators expose read-only,
    bounded indices in the original placement order.
    """

    position_ids: IntArray
    corner_normals: RenderPositions


@dataclass(frozen=True)
class FrozenRender(PreparedRenderGeometry):
    """The welded smooth normals pinned by the similarity and reference recipes."""

    position_ids: IntArray
    smooth_normals: FloatArray

    def normals_for(self, faces: IntArray) -> FloatArray:
        import numpy as np

        points = self.vertices[faces]
        flat = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
        lengths = np.linalg.norm(flat, axis=1, keepdims=True)
        flat = flat / np.where(lengths == 0, 1.0, lengths)
        smooth = self.smooth_normals[self.position_ids[faces]]
        cosine = np.sum(smooth * flat[:, None, :], axis=2)
        t = np.clip((cosine - 0.75) / (0.92 - 0.75), 0.0, 1.0)
        t = (t * t * (3.0 - 2.0 * t))[..., None]
        normals = t * smooth + (1.0 - t) * flat[:, None, :]
        lengths = np.linalg.norm(normals, axis=2, keepdims=True)
        return normals / np.where(lengths == 0, 1.0, lengths)


def prepare_frozen_render(
    geometry: PreparedRenderGeometry, *, face_chunk_size: int = 64_000
) -> FrozenRender:
    """Keep the original accumulation order and precision for encoder inputs."""
    import numpy as np

    _validate_chunk(face_chunk_size)
    verts = geometry.vertices
    pos_id = weld_positions(geometry)
    n_pos = int(pos_id.max()) + 1

    # Angle-weighted object-space normals are shared across every camera.
    # Accumulate bounded facet chunks into the whole welded-position table.
    vacc = np.zeros((n_pos, 3), dtype=np.float64)
    for fc in geometry.face_chunks(face_chunk_size):
        f_obj = verts[fc]  # (c, 3, 3)
        fn = np.cross(f_obj[:, 1] - f_obj[:, 0], f_obj[:, 2] - f_obj[:, 0])
        normal_lengths = np.linalg.norm(fn, axis=1, keepdims=True)
        fn = fn / np.where(normal_lengths == 0, 1.0, normal_lengths)
        del normal_lengths
        # Angle-weighted normals (Thürmer–Wüthrich): weight each face's
        # contribution to a vertex by the triangle's interior angle there.
        # Plain incident-face averaging over-counts directions that simply
        # have more (or thinner) triangles — which skews the normal at mesh
        # "poles" (many triangles fanning into one vertex) and irregular
        # tessellation, the source of the radial "fan" streaks. Angle weights
        # make the smoothed normal independent of how the surface is cut up.
        e_ab = f_obj[:, [1, 2, 0]] - f_obj  # edge to "next" corner, per corner
        e_ac = f_obj[:, [2, 0, 1]] - f_obj  # edge to "prev" corner, per corner
        e_ab /= np.maximum(np.linalg.norm(e_ab, axis=2, keepdims=True), 1e-20)
        e_ac /= np.maximum(np.linalg.norm(e_ac, axis=2, keepdims=True), 1e-20)
        ang = np.arccos(np.clip(np.sum(e_ab * e_ac, axis=2), -1.0, 1.0))  # (c,3)
        flat_pos = pos_id[fc].ravel()  # (3c,) welded id per face corner
        # Each corner contributes its face normal scaled by that corner angle.
        fn_per_corner = np.repeat(fn, 3, axis=0) * ang.ravel()[:, None]  # (3c,3)
        for a in range(3):
            vacc[:, a] += np.bincount(
                flat_pos, weights=fn_per_corner[:, a], minlength=n_pos
            )
        del f_obj, fn, flat_pos, fn_per_corner, e_ab, e_ac, ang
    accumulated_lengths = np.linalg.norm(vacc, axis=1, keepdims=True)
    vsm = vacc / np.where(accumulated_lengths == 0, 1.0, accumulated_lengths)
    del vacc, accumulated_lengths

    pos_id.flags.writeable = False
    vsm.flags.writeable = False
    return FrozenRender(verts, geometry.face_count, geometry.face_chunks, pos_id, vsm)


def prepare_frozen_mesh_render(
    mesh: RenderableMesh | None, *, face_chunk_size: int = 64_000
) -> FrozenRender | None:
    geometry = prepare_mesh(mesh)
    return (
        None
        if geometry is None
        else prepare_frozen_render(geometry, face_chunk_size=face_chunk_size)
    )


def prepare_mesh_render(
    mesh: RenderableMesh | None, *, face_chunk_size: int = 64_000
) -> PreparedRender | None:
    """Snapshot source arrays and prepare shared normals once for any camera."""
    _validate_chunk(face_chunk_size)
    geometry = prepare_mesh(mesh)
    return None if geometry is None else _prepare_normals(geometry, face_chunk_size)


def prepare_scene_render(
    scene: ExpandedScene, *, face_chunk_size: int = 64_000
) -> PreparedRender:
    """Admit retained resources before allocating owned render preparation."""
    _validate_chunk(face_chunk_size)
    return _prepare_normals(prepare_scene(scene), face_chunk_size)


class NormalKernels(Protocol):
    """Bit-exact replacements for studio normal preparation."""

    def weld_ids(self, vertices: RenderPositions, step: float) -> IntArray | None:
        """Return sorted position identities, or defer to the reference."""
        ...

    def face_frame(
        self, points: RenderPositions
    ) -> tuple[RenderPositions, FloatArray]: ...

    def crease_normals(
        self,
        face_normals: RenderPositions,
        angles: NDArray[np.float32],
        corner_positions: NDArray[np.int32],
        position_count: int,
        crease: float,
        coplanar: float,
    ) -> tuple[RenderPositions, NDArray[np.uint32]] | None:
        """Return writable normals and whole pending fans in position order."""
        ...


_normal_kernels: ContextVar[NormalKernels | None] = ContextVar(
    "normal_kernels", default=None
)


@contextmanager
def normal_kernels(kernels: NormalKernels) -> Generator[None]:
    """Apply the supplied operations only within the current render."""
    with _normal_kernels.set(kernels):
        yield


def face_frame_reference(
    triangles: RenderPositions,
) -> tuple[RenderPositions, FloatArray]:
    """Return one unit normal and three corner angle cosines per triangle."""
    import numpy as np

    # Wide intermediates avoid overflow when normalizing cross products
    # from finite float32 positions with a large coordinate range.
    points = triangles.astype(np.float64)
    # Write the rotated edges directly into their output buffer.
    edges = np.empty_like(points)
    np.subtract(points[:, 1], points[:, 0], out=edges[:, 0])
    np.subtract(points[:, 2], points[:, 1], out=edges[:, 1])
    np.subtract(points[:, 0], points[:, 2], out=edges[:, 2])
    normals = np.cross(edges[:, 0], -edges[:, 2])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    normals /= np.where(lengths == 0, 1, lengths)
    edge_lengths = np.linalg.norm(edges, axis=2, keepdims=True)
    edges /= np.where(edge_lengths == 0, 1, edge_lengths)
    cosines = np.empty((len(edges), 3), dtype=edges.dtype)
    for corner, previous in enumerate((2, 0, 1)):
        edge, adjacent = edges[:, corner], edges[:, previous]
        # Keep the component sum in the same order as the reduction.
        cosines[:, corner] = -(
            edge[:, 0] * adjacent[:, 0]
            + edge[:, 1] * adjacent[:, 1]
            + edge[:, 2] * adjacent[:, 2]
        )
    return normals.astype(np.float32), cosines


def weld_positions(geometry: PreparedRenderGeometry) -> IntArray:
    """Return canonical position identities without computing corner normals."""
    import numpy as np

    verts = geometry.vertices
    lower, upper = coordinate_bounds(verts)
    extent = float(np.linalg.norm(upper - lower)) or 1.0
    step = extent * 1e-5
    kernels = _normal_kernels.get()
    pos_id = kernels.weld_ids(verts, step) if kernels is not None else None
    if pos_id is None:
        pos_id = _weld_ids_reference(verts, step)
    pos_id.flags.writeable = False
    return pos_id


def _weld_ids_reference(verts: RenderPositions, step: float) -> IntArray:
    import numpy as np

    q = np.round(verts / step).astype(np.int64)
    q -= q.min(axis=0)
    span = q.max(axis=0) + 1
    key = (q[:, 0] * span[1] + q[:, 1]) * span[2] + q[:, 2]
    del q  # Release the three coordinates before allocating the inverse.
    _, pos_id = np.unique(key, return_inverse=True)
    return pos_id


def prepare_normals(
    geometry: PreparedRenderGeometry,
    *,
    face_chunk_size: int = 64_000,
    position_ids: IntArray | None = None,
) -> PreparedRender:
    """Complete owned geometry, optionally reusing validated canonical welding."""
    _validate_chunk(face_chunk_size)
    return _prepare_normals(geometry, face_chunk_size, position_ids=position_ids)


def _prepare_normals(
    geometry: PreparedRenderGeometry,
    face_chunk_size: int,
    *,
    position_ids: IntArray | None = None,
) -> PreparedRender:
    import numpy as np

    verts = geometry.vertices
    if position_ids is not None and position_ids.dtype.kind not in "iu":
        raise ValueError("invalid_render_welding")
    pos_id = (
        weld_positions(geometry)
        if position_ids is None
        else np.asarray(position_ids, dtype=np.int64)
    )
    if pos_id.shape != (len(verts),) or pos_id.min() < 0 or pos_id.max() >= len(verts):
        raise ValueError("invalid_render_welding")
    n_pos = int(pos_id.max()) + 1

    kernels = _normal_kernels.get()
    frame = face_frame_reference if kernels is None else kernels.face_frame
    face_normals = np.empty((geometry.face_count, 3), dtype=np.float32)
    corner_angles = np.empty((geometry.face_count, 3), dtype=np.float32)
    corner_positions = np.empty((geometry.face_count, 3), dtype=np.int32)
    start = 0
    for faces in geometry.face_chunks(face_chunk_size):
        end = start + len(faces)
        face_normals[start:end], cosines = frame(verts[faces])
        corner_angles[start:end] = np.arccos(np.clip(cosines, -1, 1))
        corner_positions[start:end] = pos_id[faces]
        start = end
    if start != geometry.face_count:
        raise ValueError("invalid_render_face_count")
    corner_normals = _crease_normals(
        face_normals, corner_angles.ravel(), corner_positions.ravel(), n_pos
    )
    pos_id.flags.writeable = False
    corner_normals.flags.writeable = False
    return PreparedRender(
        verts, geometry.face_count, geometry.face_chunks, pos_id, corner_normals
    )


def _crease_normals(
    face_normals: RenderPositions,
    angles: NDArray[np.float32],
    corner_positions: NDArray[np.int32],
    position_count: int,
) -> RenderPositions:
    """Evaluate the same crease filter for every incident face at a welded vertex.

    Group by valence to batch a ragged adjacency table into rectangular tiles.
    Even a single unusually high-valence vertex only allocates bounded tiles.
    Preserve the face normal exactly when all contributing normals are coplanar.
    """
    import numpy as np

    kernels = _normal_kernels.get()
    native = (
        kernels.crease_normals(
            face_normals,
            angles,
            corner_positions,
            position_count,
            _CREASE_COSINE,
            _COPLANAR_COSINE,
        )
        if kernels is not None
        else None
    )
    if native is None:
        degrees = np.bincount(corner_positions, minlength=position_count)
        ordered_corners = np.argsort(corner_positions, kind="stable")
        offsets = np.concatenate(([0], np.cumsum(degrees)))
        output = np.repeat(face_normals, 3, axis=0)
    else:
        output, ordered_corners = native
        if not len(ordered_corners):
            return output.reshape(-1, 3, 3)
        # A borderline dot product needs the running BLAS implementation.
        # Each pending group includes all neighbours in source order.
        ids = corner_positions[ordered_corners]
        changes = np.flatnonzero(ids[1:] != ids[:-1]) + 1
        offsets = np.concatenate(([0], changes, [len(ids)]))
        degrees = np.diff(offsets)
    by_degree = np.argsort(degrees, kind="stable")
    degree_values, group_counts = np.unique(degrees, return_counts=True)
    group_start = 0

    def resolve(
        sums: RenderPositions, own: RenderPositions, varied: NDArray[np.bool_]
    ) -> RenderPositions:
        lengths = np.linalg.norm(sums, axis=-1, keepdims=True)
        valid = varied[..., None] & (lengths > 0)
        np.divide(sums, lengths, out=sums, where=valid)
        return np.where(valid, sums, own)

    for degree, group_count in zip(
        degree_values.tolist(), group_counts.tolist(), strict=True
    ):
        positions = by_degree[group_start : group_start + group_count]
        group_start += group_count
        if degree < 2:
            continue
        if degree * degree <= _CORNER_PAIR_BUDGET:
            batch_size = max(1, _CORNER_PAIR_BUDGET // (degree * degree))
            incident = np.arange(degree)
            for start in range(0, len(positions), batch_size):
                first = offsets[positions[start : start + batch_size]]
                corners = ordered_corners[first[:, None] + incident]
                normals = face_normals[corners // 3]
                dots = normals @ normals.swapaxes(1, 2)
                match = dots >= _CREASE_COSINE
                sums = match @ (normals * angles[corners, None])
                varied = np.any(match & (dots < _COPLANAR_COSINE), axis=-1)
                output[corners] = resolve(sums, normals, varied)
            continue
        for position in positions:
            corners = ordered_corners[offsets[position] : offsets[position + 1]]
            normals = face_normals[corners // 3]
            # Fans on a plane often have hundreds of duplicate directions.
            # They share one contribution per direction instead of expanding
            # a quadratic array of repeated face-corner pairs.
            directions, mapping = np.unique(normals, axis=0, return_inverse=True)
            weights = np.bincount(mapping, weights=angles[corners]).astype(np.float32)
            weighted = directions * weights[:, None]
            result = np.empty_like(directions)
            tile = math.isqrt(_CORNER_PAIR_BUDGET)
            for start in range(0, len(directions), tile):
                own = directions[start : start + tile]
                sums = np.zeros_like(own)
                varied = np.zeros(len(own), dtype=bool)
                for neighbor in range(0, len(directions), tile):
                    dots = own @ directions[neighbor : neighbor + tile].T
                    match = dots >= _CREASE_COSINE
                    sums += match @ weighted[neighbor : neighbor + tile]
                    varied |= np.any(match & (dots < _COPLANAR_COSINE), axis=-1)
                result[start : start + len(own)] = resolve(sums, own, varied)
            output[corners] = result[mapping]
    return output.reshape(-1, 3, 3)
