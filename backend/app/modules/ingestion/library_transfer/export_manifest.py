"""What an exported manifest says about the library of one person.

Owns the reads behind ``manifest.json`` and its shape: the Models the person can see,
their Artifacts, tags and part groups, the multipart compositions, the Print Jobs and
the Saved Views. Related rows are read in sets, so the number of statements does not
grow with the library. Nothing here writes to the database or reads stored bytes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Literal, TypedDict

from printstash_core.mesh.measurements import encode_volume
from sqlalchemy import NotNullable
from sqlalchemy.orm import class_mapper, lazyload
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionTagLink,
    File,
    FileTagLink,
    Metadata,
    Model,
    ModelStar,
    ModelTagLink,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartModelTagLink,
    MultipartPart,
    PartGroup,
    PartOption,
    PrintJob,
    Tag,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.db.volume_metadata import read_volume
from app.modules.identity import rbac
from app.modules.ingestion.library_transfer import saved_views
from app.modules.ingestion.library_transfer.manifest import FORMAT, LEGACY_FORMAT
from app.modules.ingestion.library_transfer.provenance_contexts import ProvenArtifact
from app.modules.library import design_versions


@dataclass(frozen=True)
class ExportedManifest:
    """A manifest ready to encode, with the rows whose bytes go beside it.

    ``artifacts`` holds what provenance needs of them, by Model id and Artifact id.
    """

    content: dict[str, object]
    models: Sequence[Model]
    artifacts: dict[int, dict[int, ProvenArtifact]]
    file_entries: list[tuple[File, str]]


class _PortablePartGroup(TypedDict):
    name: str
    options: list[dict[str, str | bool | int | None]]


class _PortableMultipartPart(TypedDict):
    name: str
    choices: list[dict[str, object]]


@dataclass(frozen=True)
class _ModelRelations:
    """The rows that belong to the exported Models, keyed by their owner's id."""

    collection_paths: dict[int, str]
    files: dict[int, list[File]]
    part_groups: dict[int, list[_PortablePartGroup]]
    metadata: dict[int, Metadata]
    tags: dict[int, list[str]]
    collection_tags: dict[int, list[str]]
    file_tags: dict[int, list[str]]
    starred: set[int]
    histories: dict[int, list[design_versions.PortableVersion]] | None


@dataclass(frozen=True)
class _CompositionRelations:
    """The rows that belong to the exported compositions, keyed by their owner's id."""

    collection_paths: dict[int, str]
    tags: dict[int, list[str]]
    starred: set[int]
    parts: dict[int, list[MultipartPart]]
    choices: dict[int, list[MultipartModelChoice]]


def _json_value(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def build_manifest(
    session: Session,
    user: User,
    visible_ids: SelectOfScalar[int],
    *,
    version: Literal[1, 2],
) -> ExportedManifest:
    """Describe every Model in ``visible_ids``, and the rest of the user's library."""
    mapper = class_mapper(Model)
    models = session.exec(
        select(Model)
        .options(
            lazyload(mapper.get_property("tags").class_attribute),
            lazyload(mapper.get_property("collection_rel").class_attribute),
        )
        .where(col(Model.id).in_(visible_ids))
        .order_by(col(Model.id).asc())
    ).all()
    collection_paths = _collection_paths(session, visible_ids)
    files = session.exec(
        select(File)
        .where(col(File.model_id).in_(visible_ids), live(File))
        .order_by(col(File.model_id).asc(), col(File.version).asc())
    ).all()
    visible_model_ids = {stored_id(model) for model in models}
    visible_file_ids = {stored_id(file) for file in files}
    part_groups = _part_groups(
        session, visible_ids, visible_model_ids, visible_file_ids
    )
    metadata = {
        row.file_id: row
        for row in session.exec(
            select(Metadata)
            .join(File, col(File.id) == col(Metadata.file_id))
            .where(col(File.model_id).in_(visible_ids), live(File))
        ).all()
    }
    tags = _model_tags(session, visible_ids)
    collection_tags = _collection_tags(session)
    file_tags = _file_tags(session, visible_ids)
    jobs = session.exec(
        select(PrintJob)
        .where(col(PrintJob.model_id).in_(visible_ids), live(PrintJob))
        .order_by(col(PrintJob.id).asc())
    ).all()
    starred = set(
        session.exec(
            select(ModelStar.model_id).where(
                ModelStar.user_id == user.id,
                col(ModelStar.model_id).in_(visible_ids),
            )
        ).all()
    )
    exported_at = utcnow().isoformat()
    portable_views = saved_views.export_saved_views(session, user)

    files_by_model: dict[int, list[File]] = {}
    for row in files:
        files_by_model.setdefault(row.model_id, []).append(row)
    relations = _ModelRelations(
        collection_paths=collection_paths,
        files=files_by_model,
        part_groups=part_groups,
        metadata=metadata,
        tags=tags,
        collection_tags=collection_tags,
        file_tags=file_tags,
        starred=starred,
        histories=(
            design_versions.portable_histories(session, visible_ids)
            if version != 1
            else None
        ),
    )
    file_entries: list[tuple[File, str]] = []
    portable_models: list[dict[str, object]] = []
    artifacts: dict[int, dict[int, ProvenArtifact]] = {}
    for model in models:
        if model.id is None:
            continue
        portable_artifacts, model_entries = _portable_artifacts(model, relations)
        portable_models.append(_portable_model(model, relations, portable_artifacts))
        artifacts[model.id] = {
            file.id: ProvenArtifact(
                sha256=file.sha256, file_type=file.file_type, size_bytes=file.size_bytes
            )
            for file, _entry in model_entries
            if file.id is not None
        }
        file_entries.extend(model_entries)
    compositions = _portable_compositions(
        session, user, visible_model_ids, visible_file_ids
    )
    return ExportedManifest(
        content={
            "format": LEGACY_FORMAT if version == 1 else FORMAT,
            "exported_at": exported_at,
            "models": portable_models,
            "print_jobs": [_portable_print_job(job) for job in jobs],
            "saved_views": portable_views,
            "multipart_models": compositions,
        },
        models=models,
        artifacts=artifacts,
        file_entries=file_entries,
    )


def _collection_paths(
    session: Session, visible_ids: SelectOfScalar[int]
) -> dict[int, str]:
    return dict(
        session.exec(
            select(NotNullable(col(Collection.id)), col(Collection.path)).where(
                col(Collection.id).in_(
                    select(col(Model.collection_id)).where(
                        col(Model.id).in_(visible_ids)
                    )
                )
            )
        ).all()
    )


def _part_groups(
    session: Session,
    visible_ids: SelectOfScalar[int],
    visible_model_ids: set[int],
    visible_file_ids: set[int],
) -> dict[int, list[_PortablePartGroup]]:
    """Read each Model's part groups, leaving out a group with a hidden option.

    A group that lost one of its options would come back as a different choice, so it
    does not travel at all.
    """
    portable_groups: dict[int, dict[int, _PortablePartGroup]] = {}
    incomplete_group_ids: set[int] = set()
    for group, option in session.exec(
        select(PartGroup, PartOption)
        .join(PartOption, col(PartOption.part_group_id) == col(PartGroup.id))
        .where(col(PartGroup.model_id).in_(visible_ids))
        .order_by(col(PartGroup.sort_order).asc(), col(PartOption.sort_order).asc())
    ).all():
        assert group.id is not None
        if (
            option.file_id is not None
            and option.file_id not in visible_file_ids
            or option.model_id is not None
            and option.model_id not in visible_model_ids
        ):
            incomplete_group_ids.add(group.id)
            continue
        portable_group = portable_groups.setdefault(group.model_id, {}).setdefault(
            group.id, {"name": group.name, "options": []}
        )
        portable_option: dict[str, str | bool | int | None] = {
            "name": option.name,
            "is_default": option.is_default,
        }
        if option.model_id is not None:
            portable_option["model_source_id"] = option.model_id
        else:
            portable_option["artifact_source_id"] = option.file_id
        portable_group["options"].append(portable_option)
    return {
        model_id: [
            group
            for group_id, group in groups.items()
            if group_id not in incomplete_group_ids
        ]
        for model_id, groups in portable_groups.items()
    }


def _model_tags(
    session: Session, visible_ids: SelectOfScalar[int]
) -> dict[int, list[str]]:
    tags_by_model: dict[int, list[str]] = {}
    for model_id, tag_name in session.exec(
        select(ModelTagLink.model_id, Tag.name)
        .join(Tag, col(Tag.id) == col(ModelTagLink.tag_id))
        .where(col(ModelTagLink.model_id).in_(visible_ids), live(Tag))
        .order_by(col(ModelTagLink.model_id).asc(), col(Tag.name).asc())
    ).all():
        if model_id is not None:
            tags_by_model.setdefault(int(model_id), []).append(tag_name)
    return tags_by_model


def _collection_tags(session: Session) -> dict[int, list[str]]:
    tags_by_collection: dict[int, list[str]] = {}
    for collection_id, tag_name in session.exec(
        select(CollectionTagLink.collection_id, Tag.name)
        .join(Tag, col(Tag.id) == col(CollectionTagLink.tag_id))
        .where(live(Tag))
        .order_by(col(CollectionTagLink.collection_id).asc(), col(Tag.name).asc())
    ).all():
        if collection_id is not None:
            tags_by_collection.setdefault(int(collection_id), []).append(tag_name)
    return tags_by_collection


def _file_tags(
    session: Session, visible_ids: SelectOfScalar[int]
) -> dict[int, list[str]]:
    tags_by_file: dict[int, list[str]] = {}
    for file_id, tag_name in session.exec(
        select(FileTagLink.file_id, Tag.name)
        .join(Tag, col(Tag.id) == col(FileTagLink.tag_id))
        .where(
            col(FileTagLink.file_id).in_(
                select(File.id).where(col(File.model_id).in_(visible_ids), live(File))
            ),
            live(Tag),
        )
        .order_by(col(FileTagLink.file_id).asc(), col(Tag.name).asc())
    ).all():
        if file_id is not None:
            tags_by_file.setdefault(int(file_id), []).append(tag_name)
    return tags_by_file


def _portable_artifacts(
    model: Model, relations: _ModelRelations
) -> tuple[list[dict[str, object]], list[tuple[File, str]]]:
    """Describe the Artifacts of one Model, and name the archive entry of each."""
    assert model.id is not None
    entries: list[tuple[File, str]] = []
    artifacts: list[dict[str, object]] = []
    for artifact in relations.files.get(model.id, []):
        if artifact.id is None:
            continue
        entry = (
            f"blobs/{model.hash}/{artifact.version}-{artifact.id}-"
            f"{Path(artifact.original_filename).name}"
        )
        entries.append((artifact, entry))
        artifacts.append(
            _portable_artifact(
                artifact,
                entry,
                relations.metadata.get(artifact.id),
                relations.file_tags.get(artifact.id, []),
            )
            | (
                {"design_version_source_id": artifact.design_version_id}
                if relations.histories is not None
                else {}
            )
        )
    return artifacts, entries


def _portable_model(
    model: Model, relations: _ModelRelations, artifacts: list[dict[str, object]]
) -> dict[str, object]:
    return {
        "source_id": model.id,
        "name": model.name,
        "slug": model.slug,
        "hash": model.hash,
        "description": model.description,
        "source_url": model.source_url,
        "collection": relations.collection_paths.get(model.collection_id),
        "collection_tags": relations.collection_tags.get(model.collection_id or 0, []),
        "tags": relations.tags.get(model.id or 0, []),
        "starred": model.id in relations.starred,
        "artifacts": artifacts,
        **(
            {
                "design_versions": relations.histories.get(stored_id(model), []),
                "active_design_version_source_id": model.active_design_version_id,
            }
            if relations.histories is not None
            else {}
        ),
        "part_groups": relations.part_groups.get(model.id, []),
    }


def _portable_artifact(
    artifact: File, entry: str, metadata: Metadata | None, tags: list[str]
) -> dict[str, object]:
    """Describe one Artifact.

    Row timestamps stay behind, because the imported row gets its own. The volume
    columns are replaced by their public measurement contract.
    """
    return {
        "source_id": artifact.id,
        "entry": entry,
        "original_filename": artifact.original_filename,
        "file_type": artifact.file_type.value,
        "version": artifact.version,
        "size_bytes": artifact.size_bytes,
        "sha256": artifact.sha256,
        "revision_label": artifact.revision_label,
        "revision_status": _json_value(artifact.revision_status),
        "revision_notes": artifact.revision_notes,
        "is_recommended": artifact.is_recommended,
        **({"manual_promotion_only": True} if artifact.manual_promotion_only else {}),
        "tags": tags,
        "metadata": {
            **{
                key: _json_value(value)
                for key, value in metadata.model_dump(
                    exclude={
                        "id",
                        "file_id",
                        "created_at",
                        "volume_state",
                        "volume_method",
                        "volume_unavailable_cause",
                        "volume_not_calculated_cause",
                    }
                ).items()
            },
            "volume_measurement": encode_volume(read_volume(metadata)),
        }
        if metadata
        else {},
    }


def _portable_compositions(
    session: Session,
    user: User,
    visible_model_ids: set[int],
    visible_file_ids: set[int],
) -> list[dict[str, object]]:
    """Describe the multipart compositions the user can see."""
    aggregate_stmt = select(MultipartModel).where(live(MultipartModel))
    if not user.is_superuser:
        aggregate_stmt = aggregate_stmt.where(
            col(MultipartModel.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user)
            )
        )
    aggregates = session.exec(
        aggregate_stmt.order_by(col(MultipartModel.id).asc())
    ).all()
    relations = _composition_relations(
        session, user, aggregate_stmt, any_exported=bool(aggregates)
    )
    return [
        _portable_composition(aggregate, relations, visible_model_ids, visible_file_ids)
        for aggregate in aggregates
        if aggregate.id is not None
    ]


def _composition_relations(
    session: Session,
    user: User,
    aggregate_stmt: SelectOfScalar[MultipartModel],
    *,
    any_exported: bool,
) -> _CompositionRelations:
    aggregate_ids = aggregate_stmt.with_only_columns(col(MultipartModel.id))
    collection_paths = dict(
        session.exec(
            select(NotNullable(col(Collection.id)), col(Collection.path)).where(
                col(Collection.id).in_(
                    aggregate_stmt.with_only_columns(col(MultipartModel.collection_id))
                )
            )
        ).all()
    )
    tags_by_aggregate: dict[int, list[str]] = {}
    if any_exported:
        aggregate_tag_rows = session.exec(
            select(MultipartModelTagLink.multipart_model_id, Tag.name)
            .join(Tag, col(Tag.id) == col(MultipartModelTagLink.tag_id))
            .where(
                col(MultipartModelTagLink.multipart_model_id).in_(aggregate_ids),
                live(Tag),
            )
            .order_by(
                col(MultipartModelTagLink.multipart_model_id).asc(), col(Tag.name).asc()
            )
        ).all()
        for aggregate_id, tag_name in aggregate_tag_rows:
            tags_by_aggregate.setdefault(int(aggregate_id), []).append(tag_name)
    starred_aggregate_ids = set(
        session.exec(
            select(MultipartModelStar.multipart_model_id).where(
                MultipartModelStar.user_id == user.id,
                col(MultipartModelStar.multipart_model_id).in_(aggregate_ids),
            )
        ).all()
        if any_exported
        else []
    )
    parts_by_aggregate: defaultdict[int, list[MultipartPart]] = defaultdict(list)
    part_scope = select(MultipartPart).where(
        col(MultipartPart.multipart_model_id).in_(aggregate_ids)
    )
    for part in session.exec(part_scope.order_by(col(MultipartPart.sort_order))):
        parts_by_aggregate[part.multipart_model_id].append(part)
    choices_by_part: defaultdict[int, list[MultipartModelChoice]] = defaultdict(list)
    for choice in session.exec(
        select(MultipartModelChoice)
        .where(
            col(MultipartModelChoice.multipart_part_id).in_(
                part_scope.with_only_columns(col(MultipartPart.id))
            )
        )
        .order_by(col(MultipartModelChoice.sort_order))
    ):
        choices_by_part[choice.multipart_part_id].append(choice)
    return _CompositionRelations(
        collection_paths=collection_paths,
        tags=tags_by_aggregate,
        starred=starred_aggregate_ids,
        parts=parts_by_aggregate,
        choices=choices_by_part,
    )


def _portable_composition(
    aggregate: MultipartModel,
    relations: _CompositionRelations,
    visible_model_ids: set[int],
    visible_file_ids: set[int],
) -> dict[str, object]:
    """Describe one composition through the choices the user can see.

    A part left without choices is dropped, and so is a cover Model that no remaining
    choice names.
    """
    assert aggregate.id is not None
    portable_parts: list[_PortableMultipartPart] = []
    for part in relations.parts.get(aggregate.id, []):
        portable_choices = _portable_choices(
            relations.choices.get(part.id, []), visible_model_ids, visible_file_ids
        )
        if portable_choices:
            portable_parts.append({"name": part.name, "choices": portable_choices})
    portable_aggregate: dict[str, object] = {
        "source_id": aggregate.id,
        "name": aggregate.name,
        "slug": aggregate.slug,
        "description": aggregate.description,
        "collection": relations.collection_paths.get(aggregate.collection_id),
        "tags": relations.tags.get(int(aggregate.id), []),
        "starred": int(aggregate.id) in relations.starred,
        "cover_image_url": aggregate.cover_image_url,
        "parts": portable_parts,
    }
    if aggregate.cover_model_id in visible_model_ids and any(
        choice.get("model_source_id") == aggregate.cover_model_id
        for part in portable_parts
        for choice in part["choices"]
    ):
        portable_aggregate["cover_model_source_id"] = aggregate.cover_model_id
    return portable_aggregate


def _portable_choices(
    choices: list[MultipartModelChoice],
    visible_model_ids: set[int],
    visible_file_ids: set[int],
) -> list[dict[str, object]]:
    portable_choices: list[dict[str, object]] = []
    for choice in choices:
        if choice.model_id not in visible_model_ids:
            continue
        source_file_id = getattr(choice, "source_file_id", None)
        if source_file_id is not None and source_file_id not in visible_file_ids:
            continue
        portable_choice: dict[str, object] = {
            "model_source_id": int(choice.model_id),
        }
        if source_file_id is not None:
            portable_choice["artifact_source_id"] = int(source_file_id)
        label = getattr(choice, "label", None)
        if label is not None:
            portable_choice["label"] = label
        portable_choices.append(portable_choice)
    return portable_choices


def _portable_print_job(job: PrintJob) -> dict[str, object]:
    return {
        "source_id": job.id,
        "model_source_id": job.model_id,
        "file_source_id": job.file_id,
        "remote_filename": job.remote_filename,
        "printer_name": job.printer_name,
        "state": job.state.value,
        "source": job.source,
        "filament_used_g": job.filament_used_g,
        "actual_duration_s": job.actual_duration_s,
        "cost": job.cost,
        "filament_g_effective": job.filament_g_effective,
        "start_requested_at": _json_value(job.start_requested_at),
        "started_at": _json_value(job.started_at),
        "finished_at": _json_value(job.finished_at),
        "start_time_known": job.start_time_known,
        "finish_time_known": job.finish_time_known,
    }
