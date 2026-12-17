"""Builders for the library itself: models, artifacts, metadata, collections, tags.

These are the rows almost every test needs, and the ones where the raw table is
most misleading. Three traps the builders take away:

* **A trashed row is `deleted_at`, not a flag.** Every read path filters through
  `scopes.live()`, so `trashed=True` here is the difference between testing the
  live path and testing nothing. Spelling it as a keyword means a test never has
  to import `utcnow` to hide a row.
* **`next_file_version` is the model's own counter.** An artifact's `version`
  comes from the model it hangs under, and two artifacts sharing a version is a
  state the app cannot produce. `build_file` advances the counter the way
  ingestion does.
* **`is_recommended` is an invariant, not a column.** At most one live G-code
  revision per Design Version is the recommended one. `build_file(recommended=True)`
  clears the previous holder, so a test setting up "three revisions, the newest
  recommended" gets the state the app would actually be in.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from printstash_core.mesh.measurements import (
    VolumeLegacyUnassessed,
    VolumeMeasurement,
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
    volume_value,
)
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionTagLink,
    DesignSourceHash,
    DesignVersion,
    DesignVersionOrigin,
    DesignVersionParent,
    File,
    FileRevisionStatus,
    FileTagLink,
    FileType,
    Metadata,
    Model,
    ModelCover,
    ModelTagLink,
    MultipartModel,
    MultipartModelStar,
    MultipartModelTagLink,
    Tag,
    User,
)
from app.modules.library.volume_metadata import apply_volume
from tests.factories._support import nth, reject_aliases, save, unique_hash


def detached_model(**overrides: Any) -> Model:
    """A `Model` that is deliberately never attached to a session.

    Two things need one. A purge claim must refuse a row that was never
    persisted, and the stale-write tests need a *second* object carrying an
    existing row's primary key so the claim sees a version it did not read.
    Both are states the application can reach and neither may be saved, so
    `build_model` is the wrong tool and the shape still belongs here.

    See `detached_file` and `detached_collection` for the same idea on the other
    two tables: the pattern is "the row's *absence* from the database is what the
    test asserts on", which is why these exist beside the builders rather than
    being spelled inline.
    """
    overrides.setdefault("name", "Detached")
    overrides.setdefault("slug", "detached")
    overrides.setdefault("hash", "0" * 64)
    return Model(**overrides)


def detached_file(**overrides: Any) -> File:
    """A `File` that is deliberately never attached to a session.

    Several guards exist precisely to refuse an artifact with no id — a hard
    delete cannot reason about bytes it has no row for, and the vault audit must
    not credit ownership to something that was never written. A saved row cannot
    reach those branches at all.
    """
    overrides.setdefault("model_id", 1)
    overrides.setdefault("design_version_id", 1)
    overrides.setdefault("original_filename", "detached.stl")
    overrides.setdefault("path", "detached/detached.stl")
    overrides.setdefault("file_type", FileType.STL)
    overrides.setdefault("version", 1)
    overrides.setdefault("size_bytes", 1)
    overrides.setdefault("sha256", "0" * 64)
    return File(**overrides)


def detached_collection(**overrides: Any) -> Collection:
    """A `Collection` that is deliberately never attached to a session."""
    overrides.setdefault("name", "Detached")
    overrides.setdefault("slug", "detached")
    overrides.setdefault("path", "detached")
    return Collection(**overrides)


def build_model(
    session: Session,
    name: str = "Bracket",
    *,
    collection: Collection | None = None,
    trashed: bool | datetime = False,
    **overrides: Any,
) -> Model:
    """A library model.

    `trashed=True` puts it in the trash now; pass a datetime to control when, for
    a retention-window test. `collection` is the row, not its id, so a test never
    has to reach for `.id` on something it just built.
    """
    reject_aliases(overrides, {"deleted_at": "trashed"} if trashed else {})
    overrides.setdefault("edit_version", 1)
    index = nth("model")
    if collection is not None:
        overrides.setdefault("collection_id", collection.id)
    if trashed:
        overrides.setdefault(
            "deleted_at", trashed if isinstance(trashed, datetime) else utcnow()
        )
    overrides.setdefault("slug", f"model-{index}")
    overrides.setdefault("hash", f"{index:064d}")
    model = save(session, Model(name=name, **overrides))
    # Ingestion records the creation key with the Model; v1 binds it later.
    save(session, DesignSourceHash(sha256=model.hash, model_id=model.id))
    return model


def design_version_id_for(session: Session, model: Model) -> int:
    """The version a new artifact joins by default: the active one.

    A Model without versions gets v1, made active and bound to its creation
    key, exactly as its first ingested Artifact would create it.
    """
    if model.active_design_version_id is not None:
        return model.active_design_version_id
    version = build_design_version(session, model)
    assert version.id is not None
    return version.id


def build_design_version(
    session: Session,
    model: Model,
    *,
    parents: tuple[DesignVersion, ...] = (),
    label: str | None = None,
    notes: str | None = None,
    activate: bool | None = None,
    archived: bool = False,
    **overrides: Any,
) -> DesignVersion:
    """One Design Version under *model*, at the model's next number.

    The first version of a Model is made active (pass ``activate=False`` to
    build the unusual state of a Model with no active version). Later versions
    stay inactive unless ``activate=True``, as an upload leaves them.
    """
    assert model.id is not None
    session.refresh(model)
    first = model.active_design_version_id is None and not parents
    number = overrides.pop("number", None)
    if number is None:
        number = model.next_design_version_number
    model.next_design_version_number = max(model.next_design_version_number, number + 1)
    if archived:
        overrides.setdefault("archived_at", utcnow())
    overrides.setdefault("origin", DesignVersionOrigin.CREATED)
    version = save(
        session,
        DesignVersion(
            model_id=model.id, number=number, label=label, notes=notes, **overrides
        ),
    )
    for position, parent in enumerate(parents):
        session.add(
            DesignVersionParent(
                model_id=model.id,
                version_id=version.id,
                parent_version_id=parent.id,
                position=position,
            )
        )
    if activate or (activate is None and first):
        model.active_design_version_id = version.id
        unbound = session.get(DesignSourceHash, model.hash)
        if unbound is not None and unbound.design_version_id is None:
            unbound.design_version_id = version.id
            session.add(unbound)
    session.add(model)
    session.commit()
    session.refresh(version)
    session.refresh(model)
    return version


def build_multipart_model(
    session: Session,
    name: str = "Multipart bracket",
    *,
    collection: Collection | None = None,
    trashed: bool | datetime = False,
    **overrides: Any,
) -> MultipartModel:
    """A standalone empty multipart grouping; members are API/service state."""
    if trashed:
        overrides.setdefault(
            "deleted_at", trashed if isinstance(trashed, datetime) else utcnow()
        )
    overrides.setdefault("edit_version", 1)
    index = nth("multipart_model")
    if collection is not None:
        overrides.setdefault("collection_id", collection.id)
    overrides.setdefault("slug", f"multipart-model-{index}")
    return save(session, MultipartModel(name=name, **overrides))


def build_multipart_model_star(
    session: Session,
    user: User,
    multipart_model: MultipartModel,
    **overrides: Any,
) -> MultipartModelStar:
    """A user's favorite marker for one multipart set."""
    return save(
        session,
        MultipartModelStar(
            user_id=int(user.id),
            multipart_model_id=int(multipart_model.id),
            **overrides,
        ),
    )


def build_file(
    session: Session,
    model: Model,
    *,
    file_type: FileType | None = None,
    filename: str | None = None,
    recommended: bool = False,
    status: FileRevisionStatus | None = None,
    trashed: bool | datetime = False,
    external: bool = False,
    metadata: dict[str, Any] | None = None,
    **overrides: Any,
) -> File:
    """One artifact under *model*, at the model's next version.

    It joins ``design_version=`` when given, otherwise the active Design
    Version (v1 is created for a Model that has none).

    `recommended=True` also demotes whatever revision held the recommendation, so
    the "exactly one recommended live G-code" invariant holds without the test
    having to know about it.

    `metadata={"material_type": "PLA"}` attaches the slicer metadata row in the
    same call. Twenty test files need the pair, and the reason is structural: the
    structured filters and the cost calculations read the metadata of *this*
    artifact, so a file whose metadata hangs off a sibling matches nothing — a
    result that looks like a filter bug and is a setup bug.
    """
    reject_aliases(
        overrides,
        {
            "is_recommended": "recommended",
            "is_external": "external",
            "revision_status": "status",
            "original_filename": "filename",
        },
    )
    file_type = file_type or _type_from(filename)
    design_version = overrides.pop("design_version", None)
    design_version_id = (
        design_version.id
        if design_version is not None
        else design_version_id_for(session, model)
    )
    index = nth("file")
    version = overrides.pop("version", None)
    if version is None:
        version = model.next_file_version
        model.next_file_version += 1
        session.add(model)
    name = filename or f"artifact-{index}.{file_type.value.lower()}"
    if trashed:
        overrides.setdefault(
            "deleted_at", trashed if isinstance(trashed, datetime) else utcnow()
        )
    if recommended:
        _demote_current_recommendation(session, model, design_version_id)
    overrides.setdefault("path", f"{model.slug}/v{version}/{name}")
    overrides.setdefault("size_bytes", 1)
    overrides.setdefault("sha256", unique_hash("file_sha"))
    overrides.setdefault("viewer_requested_at", None)
    row = save(
        session,
        File(
            model_id=model.id,
            design_version_id=design_version_id,
            original_filename=name,
            file_type=file_type,
            version=version,
            revision_status=status,
            is_recommended=recommended,
            is_external=external,
            **overrides,
        ),
    )
    if metadata is not None:
        build_metadata(session, row, **metadata)
    return row


def _type_from(filename: str | None) -> FileType:
    """Derive the artifact type from its extension, defaulting to G-code.

    Named types and named filenames have to agree, and when they disagree the
    result is quietly wrong rather than an error: a `File` row of type `GCODE`
    called `part.stl` is skipped by every mesh path and picked up by every
    G-code path, so a test builds what it thinks is a mesh and asserts against
    a list that never contains it. That happened here. Deriving the type removes
    the chance to disagree; pass `file_type=` explicitly when the mismatch is
    the thing under test.
    """
    if filename is None or filename.lower().endswith(".gcode.3mf"):
        return FileType.GCODE
    suffix = filename.rsplit(".", 1)[-1].lower()
    try:
        return FileType(suffix)
    except ValueError:
        return FileType.GCODE


def _demote_current_recommendation(
    session: Session, model: Model, design_version_id: int
) -> None:
    for row in session.exec(
        select(File).where(
            File.model_id == model.id,
            File.design_version_id == design_version_id,
            File.is_recommended == True,  # noqa: E712
        )
    ).all():
        row.is_recommended = False
        session.add(row)


def build_metadata(
    session: Session,
    file: File,
    *,
    volume: VolumeMeasurement | None = None,
    **overrides: Any,
) -> Metadata:
    """One Metadata row with coherent evidence, including legacy scalar fixtures.

    A scalar override without evidence describes the old payload shape and is
    explicitly unassessed; supplying evidence never certifies that legacy value.
    """
    internal_columns = {
        "volume_state",
        "volume_method",
        "volume_unavailable_cause",
        "volume_not_calculated_cause",
    }
    if internal_columns.intersection(overrides):
        raise ValueError("use an explicit volume variant instead of internal columns")
    if volume is None:
        volume = (
            VolumeLegacyUnassessed(overrides["volume_mm3"])
            if "volume_mm3" in overrides
            else VolumeNotCalculated(
                VolumeNotCalculatedCause.NOT_APPLICABLE
                if file.file_type in (FileType.GCODE, FileType.DXF, FileType.RESIN)
                else VolumeNotCalculatedCause.ENRICHMENT_PENDING
            )
        )
    elif "volume_mm3" in overrides:
        legacy = VolumeLegacyUnassessed(overrides["volume_mm3"])
        if legacy.value_mm3 != volume_value(volume):
            raise ValueError("fixture volume scalar disagrees with evidence")
    row = Metadata(file_id=file.id, **overrides)
    apply_volume(row, volume)
    return save(session, row)


def build_collection(
    session: Session,
    name: str = "Parts",
    *,
    parent: Collection | None = None,
    trashed: bool | datetime = False,
    **overrides: Any,
) -> Collection:
    """A collection.

    `path` is the materialized ancestry the API returns and RBAC reads, so
    passing `parent` keeps it consistent instead of leaving a child whose path
    claims it is at the root.
    """
    if trashed:
        overrides.setdefault("deleted_at", utcnow() if trashed is True else trashed)
    slug = overrides.pop("slug", None) or f"{name.lower().replace(' ', '-')}"
    if parent is not None:
        overrides.setdefault("parent_id", parent.id)
        overrides.setdefault("path", f"{parent.path}/{slug}")
    else:
        overrides.setdefault("path", slug)
    return save(session, Collection(name=name, slug=slug, **overrides))


def build_tag(session: Session, name: str = "functional", **overrides: Any) -> Tag:
    overrides.setdefault("slug", name.lower().replace(" ", "-"))
    return save(session, Tag(name=name, **overrides))


def tag_model(session: Session, model: Model, tag: Tag) -> None:
    """Attach an existing tag to a model, the way the taxonomy service would."""
    session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
    session.commit()


def tag_multipart_model(
    session: Session, multipart_model: MultipartModel, tag: Tag
) -> MultipartModelTagLink:
    """Attach an existing tag directly to a multipart set."""
    return save(
        session,
        MultipartModelTagLink(
            multipart_model_id=multipart_model.id,
            tag_id=tag.id,
        ),
    )


def tag_collection(
    session: Session, collection: Collection, tag: Tag
) -> CollectionTagLink:
    """Attach an existing tag directly to a collection."""
    return save(
        session,
        CollectionTagLink(collection_id=collection.id, tag_id=tag.id),
    )


def tag_file(session: Session, file: File, tag: Tag) -> FileTagLink:
    """Attach an existing tag directly to an artifact."""
    return save(session, FileTagLink(file_id=file.id, tag_id=tag.id))


def build_model_cover(session: Session, model: Model, **overrides: Any) -> ModelCover:
    """A Model-owned cover row; storage tests publish its bytes separately."""
    if model.id is None:
        raise ValueError("model cover requires a persisted Model")
    digest = unique_hash("model-cover")
    overrides.setdefault("filename", f"{digest}.webp")
    overrides.setdefault("size_bytes", 128)
    overrides.setdefault("sha256", digest)
    return save(session, ModelCover(model_id=model.id, **overrides))
