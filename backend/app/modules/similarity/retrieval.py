"""Indexed retrieval and bounded descriptor ranking; keys never establish identity."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from itertools import permutations
from typing import NamedTuple

from sqlalchemy import false, null, true, union
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.db.models import CollectionRole, File, GeometryFingerprint, Model, User
from app.modules.identity.rbac import accessible_collection_ids_stmt
from app.modules.similarity.fingerprints import distinct_shape, live_source_predicates

PREFILTER_LIMIT = 512
# Measured on a 400-design library of look-alike families: a planted variant's
# descriptor rank reached 85, while a cloud ordering of the descriptor top 100
# put it in the top 20 in 73 of 74 directions (the descriptor alone: 49).
CLOUD_POOL_FACTOR = 5
CLOUD_CONFIRM_FACTOR = 1.5


@dataclass(frozen=True)
class Shortlist:
    fingerprint_ids: tuple[int, ...]
    examined: int
    skipped_by_budget: int
    hash_hits: tuple[int, ...] = ()
    # Targets whose surface clouds already passed ``cloud.rejects``.
    cloud_cleared: frozenset[int] = frozenset()
    rejected_by_cloud: int = 0


def editable_models(session: Session, user: User, model=Model):
    if user.is_superuser:
        return true()
    return col(model.collection_id).in_(
        accessible_collection_ids_stmt(session, user, CollectionRole.EDIT)
    )


def hash_lookup(source: GeometryFingerprint):
    """Each arm is a direct lookup in one of the eight single-key indexes."""
    queries = []
    for group in ("physical", "normalized"):
        for index in range(4):
            column = getattr(GeometryFingerprint, f"{group}_hash_{index}")
            value = getattr(source, f"{group}_hash_{index}")
            if value is not None:
                queries.append(select(GeometryFingerprint.id).where(column == value))
    return union(*queries) if queries else select(GeometryFingerprint.id).where(false())


def find_candidates(
    session: Session,
    source: GeometryFingerprint,
    actor: User,
    *,
    limit: int = 20,
    bucket_limit: int = PREFILTER_LIMIT,
) -> Shortlist:
    if not 1 <= limit <= 100 or not 1 <= bucket_limit <= 2048:
        raise ValueError("invalid_candidate_budget")
    file = session.get(File, source.file_id)
    if (
        file is None
        or session.exec(
            select(Model.id).where(
                Model.id == file.model_id, editable_models(session, actor)
            )
        ).first()
        is None
    ):
        return Shortlist((), 0, 0)
    allowed = (
        GeometryFingerprint.algorithm_version == source.algorithm_version,
        col(GeometryFingerprint.state).in_(("ready", "partial")),
        GeometryFingerprint.source_sha256 == File.sha256,
        Model.id != file.model_id,
        distinct_shape(),
        *live_source_predicates(),
        editable_models(session, actor),
    )
    base = (
        select(GeometryFingerprint.id)
        .join(File, col(File.id) == GeometryFingerprint.file_id)
        .join(Model, col(Model.id) == File.model_id)
        .where(*allowed)
    )
    lanes = [base.where(col(GeometryFingerprint.id).in_(hash_lookup(source)))]
    if source.area_volume_ratio is not None:
        strict = base.where(
            col(GeometryFingerprint.area_volume_ratio).between(
                source.area_volume_ratio * 0.98, source.area_volume_ratio * 1.02
            )
        )
        if source.euler_characteristic is not None:
            strict = strict.where(
                GeometryFingerprint.euler_characteristic == source.euler_characteristic
            )
        if source.hull_ratio is not None:
            strict = strict.where(
                col(GeometryFingerprint.hull_ratio).between(
                    source.hull_ratio * 0.97, source.hull_ratio * 1.03
                )
            )
        for index in range(2):
            column = getattr(GeometryFingerprint, f"inertia_ratio_{index}")
            value = getattr(source, f"inertia_ratio_{index}")
            if value is not None:
                strict = strict.where(column.between(value * 0.95, value * 1.05))
        lanes.append(strict)
    # The repair lane intentionally has no Euler, manifold, component-count or
    # triangle-count equality filter. A 25%-face remesh remains eligible.
    if source.normalized_area is not None:
        lanes.append(
            base.where(
                col(GeometryFingerprint.normalized_area).between(
                    source.normalized_area * 0.85, source.normalized_area * 1.15
                )
            )
        )
    candidates: set[int] = set()
    hash_hits: set[int] = set()
    skipped = 0
    for index, lane in enumerate(lanes):
        rows = session.exec(
            lane.order_by(col(GeometryFingerprint.id)).limit(bucket_limit + 1)
        ).all()
        if len(rows) > bucket_limit:
            skipped += 1  # Lower bound, never a fabricated total beyond the cap.
        admitted = {int(row) for row in rows[:bucket_limit] if row is not None}
        candidates.update(admitted)
        if index == 0:
            hash_hits = admitted
    if not candidates:
        return Shortlist((), 0, skipped)
    return _rank_candidates(session, source, candidates, hash_hits, limit, skipped)


class _Descriptors(NamedTuple):
    volume: float | None
    d2_blob: bytes | None
    sh_blob: bytes | None
    view_blob: bytes | None


def _rank_candidates(
    session: Session,
    source: GeometryFingerprint,
    candidates: set[int],
    hash_hits: set[int],
    limit: int,
    skipped: int,
) -> Shortlist:
    # A cloud is larger than all the other descriptors combined. Include it
    # in the first read only when the entire bucket fits the alignment pool.
    pool_size = limit * CLOUD_POOL_FACTOR
    inline = source.cloud_blob is not None and len(candidates) <= pool_size
    rows = session.execute(
        sa_select(
            col(GeometryFingerprint.id),
            col(GeometryFingerprint.volume),
            col(GeometryFingerprint.d2_blob),
            col(GeometryFingerprint.sh_blob),
            col(GeometryFingerprint.view_blob),
            col(GeometryFingerprint.cloud_blob) if inline else null(),
        ).where(col(GeometryFingerprint.id).in_(candidates))
    ).all()
    clouds: dict[int, bytes] = {}
    scored = []
    for target, volume, d2, sh, views, cloud in rows:
        assert target is not None
        if cloud is not None:
            clouds[target] = cloud
        score = descriptor_distance(source, _Descriptors(volume, d2, sh, views))
        if target in hash_hits or score is not None and score <= 0.25:
            scored.append(
                (
                    0 if target in hash_hits else 1,
                    score if score is not None else 1.0,
                    target,
                )
            )
    scored.sort()
    hits = [row[2] for row in scored if row[0] == 0]
    ranked = [row[2] for row in scored if row[0] == 1]
    rejected = 0
    cleared: frozenset[int] = frozenset()
    if source.cloud_blob is not None:
        if ranked and not inline:
            # Fetch by admitted ID in a single batch. Only descriptor order
            # determines who gets a slot, regardless of database row order.
            for target, blob in session.exec(
                select(GeometryFingerprint.id, GeometryFingerprint.cloud_blob).where(
                    col(GeometryFingerprint.id).in_(ranked[:pool_size])
                )
            ):
                if target is not None and blob is not None:
                    clouds[target] = blob
        ranked, cleared, rejected = _cloud_order(
            source.cloud_blob, ranked, clouds, limit
        )
    ordered = [*hits, *ranked]
    skipped += max(len(ordered) - limit, 0)
    kept = ordered[:limit]
    return Shortlist(
        tuple(kept),
        len(rows),
        skipped,
        tuple(target for target in kept if target in hash_hits),
        cleared & frozenset(kept),
        rejected,
    )


def _cloud_order(
    source_blob: bytes,
    ranked: list[int],
    clouds: dict[int, bytes],
    limit: int,
) -> tuple[list[int], frozenset[int], int]:
    """Reorder the descriptor shortlist by surface-cloud alignment.

    Use the cheap ``rank_score`` when the descriptor shortlist exceeds the
    exact confirmation budget. Drop clearly different shapes only after
    measuring their exact cloud scores. Survivors lead, then every
    other candidate in descriptor order, so a missing cloud only falls back.
    Exact-key hits never enter this ordering.
    """
    from printstash_core.mesh.similarity import cloud

    from app.modules.media import native_proximity

    source = cloud.SurfaceCloud.decode(source_blob)
    decoded = {}
    for target in ranked[: limit * CLOUD_POOL_FACTOR]:
        blob = clouds.get(target)
        if blob is not None:
            decoded[target] = cloud.SurfaceCloud.decode(blob)
    # Rank only to allocate scarce confirmation slots. When every cloud fits,
    # exact scores (then IDs) already determine the complete survivor order.
    slots = int(limit * CLOUD_CONFIRM_FACTOR)
    targets = list(decoded)
    index_factory = native_proximity.cloud_index_factory() if targets else None
    if len(targets) > slots:
        targets.sort(
            key=lambda target: cloud.rank_score(
                source, decoded[target], index_factory=index_factory
            )
        )
    confirmed = []
    rejected = set()
    for target in targets[:slots]:
        score = cloud.alignment_score(
            source, decoded[target], index_factory=index_factory
        )
        if score > cloud.REJECT_SCORE:
            rejected.add(target)
        else:
            confirmed.append((score, target))
    confirmed.sort()
    survivors = [target for _, target in confirmed]
    placed = set(survivors) | rejected
    return (
        [*survivors, *(target for target in ranked if target not in placed)],
        frozenset(survivors),
        len(rejected),
    )


def descriptor_distance(
    left: GeometryFingerprint, right: GeometryFingerprint | _Descriptors
) -> float | None:
    import numpy as np

    distances = []
    if (
        left.d2_blob is not None
        and right.d2_blob is not None
        and len(left.d2_blob) == len(right.d2_blob) == 256
    ):
        a, b = (
            np.frombuffer(left.d2_blob, dtype="<f4"),
            np.frombuffer(right.d2_blob, dtype="<f4"),
        )
        if np.isfinite(a).all() and np.isfinite(b).all():
            distances.append(
                (0.65, float(0.5 * np.sum((a - b) ** 2 / np.maximum(a + b, 1e-12))))
            )
    if (
        left.volume is not None
        and right.volume is not None
        and left.sh_blob is not None
        and right.sh_blob is not None
        and len(left.sh_blob) == len(right.sh_blob) == 256
    ):
        a, b = (
            np.frombuffer(left.sh_blob, dtype="<f4"),
            np.frombuffer(right.sh_blob, dtype="<f4"),
        )
        if np.isfinite(a).all() and np.isfinite(b).all():
            distances.append((0.25, float(np.clip(1 - a @ b, 0, 2) / 2)))
    if (
        left.view_blob is not None
        and right.view_blob is not None
        and len(left.view_blob) == len(right.view_blob) == 48
    ):
        distances.append((0.1, _view_distance(left.view_blob, right.view_blob)))
    if not distances:
        return None
    return sum(weight * score for weight, score in distances) / sum(
        weight for weight, _ in distances
    )


def _view_distance(left: bytes, right: bytes) -> float:
    """Minimum Hamming distance over the six axis orders and eight sign choices.

    Each axis has two opposite 64-bit views. Once it is paired with an axis
    on the other mesh, swapping its views cannot affect the other two pairs.
    Choose each cheaper orientation once, then match the axes one-to-one.
    """
    targets = tuple(struct.iter_unpack("<QQ", right))
    costs = [
        [
            min(
                (front ^ a).bit_count() + (back ^ b).bit_count(),
                (front ^ b).bit_count() + (back ^ a).bit_count(),
            )
            for a, b in targets
        ]
        for front, back in struct.iter_unpack("<QQ", left)
    ]
    return (
        min(
            costs[0][i] + costs[1][j] + costs[2][k]
            for i, j, k in permutations(range(3))
        )
        / 384
    )
