"""Restoring the Models of an archive with their tags, stars and Artifacts.

Owns the merge into a library that may already hold some of them. A Model is matched by
its hash and an Artifact by its bytes within that Model, so importing the same archive
again adds nothing. Existing rows gain tags and provenance and lose nothing. A Model in
Trash is restored as an upload of the same bytes restores it, under the same permission.

A Model commits when it is created, and again with its tags. Each Artifact then commits
on its own, so an interrupted import keeps the files it finished and a retry skips them.
"""

from __future__ import annotations

import shutil
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session, select

from app.db.models import (
    CollectionTagLink,
    File,
    FileRevisionStatus,
    FileTagLink,
    Model,
    ModelStar,
    ModelTagLink,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.ingestion import ingestion
from app.modules.ingestion.library_transfer.import_preflight import ValidatedArchive
from app.modules.ingestion.library_transfer.manifest import (
    PortableArtifact,
    PortableModel,
)
from app.modules.ingestion.library_transfer.provenance_contexts import ArtifactContext
from app.modules.library import design_versions, provenance, taxonomy
from app.modules.storage.storage_deletion import PreparedOwnedDeletion

type Progress = Callable[[int, int, int, int, str | None], None]


@dataclass(frozen=True)
class ImportedModels:
    """The library rows behind each source id of the archive, and what was counted.

    ``files`` keeps the last Artifact that the archive gave no source id under ``None``.
    """

    models: dict[int, Model]
    files: dict[int | None, File]
    created_models: int
    created_files: int
    skipped_files: int
    provenance_conflicts: int


def import_models(
    session: Session,
    archive: zipfile.ZipFile,
    validated: ValidatedArchive,
    user: User,
    *,
    staging_dir: Path,
    progress: Progress | None,
) -> ImportedModels:
    """Restore every Model of the archive, extracting new files into ``staging_dir``.

    With ``progress``, each Artifact is committed before it is reported. Everything is
    committed on return, so the session holds no write lock against other connections.
    """
    source_models: dict[int, Model] = {}
    source_files: dict[int | None, File] = {}
    created_models = created_files = skipped_files = provenance_conflicts = 0
    for model_data in validated.manifest.models:
        model = session.exec(select(Model).where(Model.hash == model_data.hash)).first()
        if model is None:
            model = _create_model(session, model_data, user)
            created_models += 1
        elif model.deleted_at is not None:
            model, _ = ingestion.resolve_or_create_model(
                session, dedup_hash=model.hash, model_name=model.name, actor=user
            )
        assert model.id is not None
        source_models[model_data.source_id] = model
        imported_versions: dict[int, int] = {}
        if model_data.design_versions is not None:
            imported_versions = design_versions.import_history(
                session,
                model,
                model_data.design_versions,
                active_source_id=model_data.active_design_version_source_id,
                created_by=user.id,
            )
            session.commit()
            session.refresh(model)
        _add_model_tags(session, model, model_data)
        session.commit()
        for artifact_data in sorted(model_data.artifacts, key=lambda row: row.version):
            contexts = (
                validated.contexts.get(
                    (model_data.source_id, artifact_data.source_id), []
                )
                if artifact_data.source_id is not None
                else []
            )
            file_row = session.exec(
                select(File).where(
                    File.model_id == model.id,
                    File.sha256 == artifact_data.sha256,
                    live(File),
                )
            ).first()
            if file_row is not None:
                conflicts = _merge_artifact(session, file_row, artifact_data, contexts)
                skipped_files += 1
            else:
                file_row, conflicts = _create_artifact(
                    session,
                    archive,
                    model,
                    artifact_data,
                    contexts,
                    staging_dir,
                    design=design_versions.ExistingDesign(
                        imported_versions[artifact_data.design_version_source_id]
                    )
                    if artifact_data.design_version_source_id is not None
                    else design_versions.SourceDesign(model.hash),
                )
                created_files += 1
                if progress is not None:
                    session.commit()
            source_files[artifact_data.source_id] = file_row
            provenance_conflicts += conflicts
            if progress is not None:
                progress(
                    created_files + skipped_files,
                    validated.artifact_count,
                    created_files,
                    skipped_files,
                    artifact_data.original_filename,
                )
        if model_data.starred:
            _star_model(session, model, user)
    session.commit()
    return ImportedModels(
        models=source_models,
        files=source_files,
        created_models=created_models,
        created_files=created_files,
        skipped_files=skipped_files,
        provenance_conflicts=provenance_conflicts,
    )


def _create_model(session: Session, model_data: PortableModel, user: User) -> Model:
    """Create and commit a Model with a slug of its own, never the archive's."""
    collection = (
        taxonomy.resolve_or_create_collection(session, model_data.collection)
        if model_data.collection
        else None
    )
    imported_name = ingestion.checked_model_name(model_data.name)
    generated_slug = ingestion.unique_model_slug(session, imported_name)
    model = Model(
        name=imported_name,
        slug=generated_slug,
        hash=model_data.hash,
        description=model_data.description,
        source_url=model_data.source_url,
        collection_id=collection.id if collection else None,
        created_by=user.id,
    )
    session.add(model)
    session.flush()
    design_versions.record_model_source(session, model)
    session.commit()
    session.refresh(model)
    return model


def _add_model_tags(session: Session, model: Model, model_data: PortableModel) -> None:
    """Stage the tags that the Model and its Collection do not have yet."""
    if model.collection_id is not None:
        collection_tags = taxonomy.resolve_or_create_tags(
            session, model_data.collection_tags
        )
        existing_collection_tag_ids = set(
            session.exec(
                select(CollectionTagLink.tag_id).where(
                    CollectionTagLink.collection_id == model.collection_id
                )
            ).all()
        )
        for tag in collection_tags:
            if tag.id not in existing_collection_tag_ids:
                session.add(
                    CollectionTagLink(collection_id=model.collection_id, tag_id=tag.id)
                )
    resolved_tags = taxonomy.resolve_or_create_tags(session, model_data.tags)
    existing_tag_ids = set(
        session.exec(
            select(ModelTagLink.tag_id).where(ModelTagLink.model_id == model.id)
        ).all()
    )
    for tag in resolved_tags:
        if tag.id not in existing_tag_ids:
            session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))


def _merge_artifact(
    session: Session,
    existing: File,
    artifact_data: PortableArtifact,
    contexts: list[ArtifactContext],
) -> int:
    """Add provenance and tags to an Artifact the Model already has, and commit.

    Returns how many imported overrides and links lost to one the library already had.
    """
    retirements, conflicts = _attach_provenance(session, existing, contexts)
    artifact_tags = taxonomy.resolve_or_create_tags(session, artifact_data.tags)
    existing_file_tag_ids = set(
        session.exec(
            select(FileTagLink.tag_id).where(FileTagLink.file_id == existing.id)
        ).all()
    )
    for tag in artifact_tags:
        if tag.id not in existing_file_tag_ids:
            session.add(FileTagLink(file_id=existing.id, tag_id=tag.id))
    provenance.finish_storage_retirements(session, retirements)
    session.commit()
    return conflicts


def _create_artifact(
    session: Session,
    archive: zipfile.ZipFile,
    model: Model,
    artifact_data: PortableArtifact,
    contexts: list[ArtifactContext],
    staging_dir: Path,
    *,
    design: design_versions.ExistingDesign | design_versions.SourceDesign,
) -> tuple[File, int]:
    """Extract one Artifact and store it through the shared ingestion path.

    Returns its row and how many imported overrides and links lost to one the library
    already had. The tags and the provenance are left for the caller's next commit,
    unless the provenance retired stored objects.
    """
    staged = (
        staging_dir
        / f"{model.id}-{artifact_data.version}-{Path(artifact_data.original_filename).name}"
    )
    with (
        archive.open(artifact_data.entry) as src,
        staged.open("xb") as dst,
    ):
        shutil.copyfileobj(src, dst)
    file_row = ingestion.persist_artifact(
        session,
        ingestion.ArtifactCommand(
            model=model,
            staged_path=staged,
            original_filename=artifact_data.original_filename,
            file_type=artifact_data.file_type,
            blob_hash=artifact_data.sha256,
            design=design,
            meta=artifact_data.metadata,
            revision=ingestion.Revision(
                label=artifact_data.revision_label,
                status=FileRevisionStatus(artifact_data.revision_status)
                if artifact_data.revision_status
                else None,
                notes=artifact_data.revision_notes,
                is_recommended=artifact_data.is_recommended,
                manual_promotion_only=artifact_data.manual_promotion_only,
            ),
        ),
    )
    artifact_tags = taxonomy.resolve_or_create_tags(session, artifact_data.tags)
    for tag in artifact_tags:
        session.add(FileTagLink(file_id=file_row.id, tag_id=tag.id))
    retirements, conflicts = _attach_provenance(session, file_row, contexts)
    if retirements:
        provenance.finish_storage_retirements(session, retirements)
        session.commit()
    return file_row, conflicts


def _attach_provenance(
    session: Session, file_row: File, contexts: list[ArtifactContext]
) -> tuple[tuple[PreparedOwnedDeletion, ...], int]:
    """Attach each context, and return the retired objects and what the library kept."""
    conflicts = 0
    retirements: list[PreparedOwnedDeletion] = []
    for context, overrides in contexts:
        merge = provenance.attach_existing_artifact(
            session, file_row, context, imported_overrides=overrides
        )
        retirements.extend(merge.storage_retirements)
        conflicts += len(merge.conflicting_override_fields) + (merge.link is None)
    return tuple(retirements), conflicts


def _star_model(session: Session, model: Model, user: User) -> None:
    exists = session.exec(
        select(ModelStar).where(
            ModelStar.user_id == user.id,
            ModelStar.model_id == model.id,
        )
    ).first()
    if exists is None:
        session.add(ModelStar(user_id=stored_id(user), model_id=stored_id(model)))
        session.commit()
