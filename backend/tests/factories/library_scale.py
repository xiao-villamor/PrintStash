"""A library at a size where the cost of a read shows: thousands of collections.

The per-row builders commit one row at a time, which is right for a test's
handful of rows and hopeless for the 25,000 collections and 100,000 Models
PrintStash commits to serving (#295). This builder writes the same rows in
bulk, encoded exactly as ``build_collection`` and ``build_model`` encode them:
live, with ``path`` extending the parent's, and each Model filed in a
collection. Unique columns are derived from row ids with a scheme no per-row
builder uses, so a scaled library and ordinary rows can share a test.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import bindparam, func, insert, update
from sqlmodel import Session, SQLModel, col, select

from app.db.models import (
    ArtifactMaterialRequirement,
    Collection,
    DesignVersion,
    DesignVersionOrigin,
    File,
    FileType,
    Metadata,
    Model,
    MultipartModel,
)

_BATCH = 500


@dataclass(frozen=True)
class ScaledLibrary:
    """What was seeded: enough to assert against without re-reading it."""

    collection_ids: tuple[int, ...]
    model_count: int


@dataclass(frozen=True)
class SlicedFor:
    """What a scaled G-code Revision says about itself."""

    material: str = "PLA"
    printer_model: str = "MK4"
    nozzle_mm: float = 0.4
    seconds: int = 3600
    grams: float = 20.0


def _columns(row: SQLModel) -> dict:
    """The row's column values, defaults included, ready for a bulk insert."""
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns  # type: ignore[attr-defined]
    }


def build_library_at_scale(
    session: Session,
    *,
    collections: int,
    models: int,
    multipart_models: int = 0,
    under: Collection | None = None,
    fanout: int = 8,
) -> ScaledLibrary:
    """Seed a tree of *collections* holding *models*, breadth first.

    Each level has *fanout* children per collection, so depth grows with the
    logarithm of the size, like a real folder tree. Pass *under* to grow the
    tree beneath an existing collection (one a user was granted, say); without
    it the first level is *fanout* roots. Models are spread round-robin over
    every seeded collection. Commits, like every builder.
    """
    if collections < 1 or models < 0 or multipart_models < 0 or fanout < 1:
        raise ValueError("library_scale_shape_invalid")
    next_id = (session.exec(select(func.max(Collection.id))).one() or 0) + 1
    level: list[tuple[int | None, str | None]] = [
        (under.id, under.path) if under is not None else (None, None)
    ]
    seeded: list[Collection] = []
    while len(seeded) < collections:
        following: list[tuple[int | None, str | None]] = []
        for parent_id, parent_path in level:
            for _ in range(fanout):
                if len(seeded) == collections:
                    break
                slug = f"scale-{next_id}"
                path = f"{parent_path}/{slug}" if parent_path else slug
                seeded.append(
                    Collection(
                        id=next_id,
                        name=f"Scale folder {next_id}",
                        slug=slug,
                        path=path,
                        parent_id=parent_id,
                    )
                )
                following.append((next_id, path))
                next_id += 1
        level = following
    rows = [_columns(collection) for collection in seeded]
    for start in range(0, len(rows), _BATCH):
        session.execute(insert(Collection.__table__), rows[start : start + _BATCH])  # type: ignore[arg-type]

    first_model = (session.exec(select(func.max(Model.id))).one() or 0) + 1
    # One Model carries every default; each row copies it and replaces only its
    # identity. Building 100,000 validated Models would dominate the seeding.
    template = _columns(Model(name="", slug="", hash="", collection_id=None))
    model_rows = []
    for offset in range(models):
        model_id = first_model + offset
        model_rows.append(
            template
            | {
                "id": model_id,
                "name": f"Scale model {model_id}",
                "slug": f"scale-model-{model_id}",
                "hash": hashlib.sha256(f"scale-model-{model_id}".encode()).hexdigest(),
                "collection_id": seeded[offset % len(seeded)].id,
            }
        )
        if len(model_rows) == _BATCH:
            session.execute(insert(Model.__table__), model_rows)  # type: ignore[arg-type]
            model_rows = []
    if model_rows:
        session.execute(insert(Model.__table__), model_rows)  # type: ignore[arg-type]
    first_group = (session.exec(select(func.max(MultipartModel.id))).one() or 0) + 1
    group_template = _columns(MultipartModel(name="", slug="", collection_id=None))
    group_rows = []
    for offset in range(multipart_models):
        group_id = first_group + offset
        group_rows.append(
            group_template
            | {
                "id": group_id,
                "name": f"Scale set {group_id}",
                "slug": f"scale-set-{group_id}",
                "collection_id": seeded[offset % len(seeded)].id,
            }
        )
        if len(group_rows) == _BATCH:
            session.execute(insert(MultipartModel.__table__), group_rows)
            group_rows = []
    if group_rows:
        session.execute(insert(MultipartModel.__table__), group_rows)
    session.commit()
    return ScaledLibrary(
        collection_ids=tuple(int(c.id) for c in seeded if c.id is not None),
        model_count=models,
    )


def slice_library_at_scale(
    session: Session, sliced_for: Callable[[int], SlicedFor]
) -> int:
    """Give every Model without a Design Version one plain G-code Revision.

    *sliced_for* receives the Model's position, so a caller decides how common
    each material, printer model and print time is. Returns how many it sliced.
    """
    model_ids = session.exec(
        select(col(Model.id))
        .where(col(Model.active_design_version_id).is_(None))
        .order_by(col(Model.id))
    ).all()
    version_id = session.exec(select(func.max(DesignVersion.id))).one() or 0
    file_id = session.exec(select(func.max(File.id))).one() or 0
    version = _columns(
        DesignVersion(model_id=1, number=1, origin=DesignVersionOrigin.CREATED)
    )
    file = _columns(
        File(
            model_id=1,
            design_version_id=1,
            path="",
            original_filename="scale.gcode",
            file_type=FileType.GCODE,
            size_bytes=1,
            sha256="",
        )
    )
    metadata = _columns(Metadata(file_id=1))
    requirement = _columns(ArtifactMaterialRequirement(file_id=1))
    for row in (metadata, requirement):
        del row["id"]
    for start in range(0, len(model_ids), _BATCH):
        batch = [
            (start + offset, model_id)
            for offset, model_id in enumerate(model_ids[start : start + _BATCH])
        ]
        facts = [(at, model_id, sliced_for(at)) for at, model_id in batch]
        session.execute(
            insert(DesignVersion.__table__),
            [
                version | {"id": version_id + at + 1, "model_id": model_id}
                for at, model_id, _ in facts
            ],
        )
        session.execute(
            insert(File.__table__),
            [
                file
                | {
                    "id": file_id + at + 1,
                    "model_id": model_id,
                    "design_version_id": version_id + at + 1,
                    "path": f"scale/{file_id + at + 1}.gcode",
                    "sha256": hashlib.sha256(
                        f"scale-file-{file_id + at + 1}".encode()
                    ).hexdigest(),
                }
                for at, model_id, _ in facts
            ],
        )
        session.execute(
            insert(Metadata.__table__),
            [
                metadata
                | {
                    "file_id": file_id + at + 1,
                    "printer_model": fact.printer_model,
                    "nozzle_diameter_mm": fact.nozzle_mm,
                    "estimated_time_s": fact.seconds,
                    "filament_weight_g": fact.grams,
                    "material_type": fact.material,
                }
                for at, _, fact in facts
            ],
        )
        session.execute(
            insert(ArtifactMaterialRequirement.__table__),
            [
                requirement
                | {"file_id": file_id + at + 1, "material_type": fact.material}
                for at, _, fact in facts
            ],
        )
        session.connection().execute(
            update(Model.__table__)
            .where(Model.__table__.c.id == bindparam("model"))
            .values(active_design_version_id=bindparam("version")),
            [
                {"model": model_id, "version": version_id + at + 1}
                for at, model_id, _ in facts
            ],
        )
    session.commit()
    return len(model_ids)
