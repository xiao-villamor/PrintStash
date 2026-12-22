"""Restoring the part groups that an archive keeps below each Model.

Owns both forms they take. They come back as the Model's own part options, and an
archive from before standalone compositions also gets each Model's groups as a
composition, so its parts stay visible and editable. In a newer archive the compositions
at the top level are authoritative, and none is made from part groups.
"""

from __future__ import annotations

from printstash_core.files import bounded_slug, slugify
from sqlmodel import Session, select

from app.db.models import (
    File,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartPart,
    User,
)
from app.db.text_bounds import column_length
from app.modules.ingestion.library_transfer.manifest import (
    PortableModel,
    PortablePartGroup,
)
from app.modules.library import part_options
from app.modules.storage import storage
from app.schemas.models import PartGroupWrite, PartOptionWrite


def restore_legacy_compositions(
    session: Session,
    models: list[PortableModel],
    user: User,
    source_models: dict[int, Model],
    source_files: dict[int | None, File],
) -> None:
    """Make a composition from each Model's part groups, and commit them together."""
    for model_data in models:
        if model_data.part_groups is None:
            continue
        _restore_legacy_multipart_model(
            session,
            user,
            source_models[model_data.source_id],
            model_data,
            source_models,
            source_files,
        )
    session.commit()


def restore_part_groups(
    session: Session,
    models: list[PortableModel],
    source_models: dict[int, Model],
    source_files: dict[int | None, File],
) -> None:
    """Replace each Model's part options with the groups of the archive.

    A group can point at another Model, so this runs once every Model exists. A Model
    whose manifest predates part groups keeps the options it has.
    """
    for model_data in models:
        if model_data.part_groups is None:
            continue
        model = source_models[model_data.source_id]
        part_options.replace_for_model(
            session,
            model.id,
            [
                PartGroupWrite(
                    name=group.name,
                    options=[
                        PartOptionWrite(
                            file_id=(
                                source_files[option.artifact_source_id].id
                                if option.artifact_source_id is not None
                                else None
                            ),
                            model_id=(
                                source_models[option.model_source_id].id
                                if option.model_source_id is not None
                                else None
                            ),
                            name=option.name,
                            is_default=option.is_default,
                        )
                        for option in group.options
                    ],
                )
                for group in model_data.part_groups
            ],
        )


def _legacy_multipart_slug(model: Model) -> str:
    """Return a reserved, stable slug for a composition materialized from v1."""
    return f"legacy-parts-{model.hash}"


def _generated_composition(session: Session, slug: str) -> MultipartModel | None:
    """Find the composition an import or an upgrade made under a reserved slug.

    A composition that a user creates or renames takes its slug from its name. A
    generated one is named after its Model, so its slug never matches its name.
    """
    aggregate = session.exec(
        select(MultipartModel).where(MultipartModel.slug == slug)
    ).first()
    if aggregate is None:
        return None
    own_slug = bounded_slug(slugify(aggregate.name), column_length(MultipartModel.slug))
    return None if own_slug == slug else aggregate


def _restore_legacy_multipart_model(
    session: Session,
    user: User,
    model: Model,
    model_data: PortableModel,
    source_models: dict[int, Model],
    source_files: dict[int | None, File],
) -> None:
    """Expose old nested part groups as a standalone composition.

    Releases before standalone multipart models stored the composition below a
    Model.  Keep those rows (they are still used by the old read/restore seam),
    but also materialize the same roles into the current independent tables so
    users can find and edit the composition in the new UI.  A source file is
    retained as choice metadata when that column is available; the owning
    Model remains the only owner of the Artifact.

    The composition is found by a slug derived from the Model hash, so a repeated
    import replaces its roles instead of adding a second one. It keeps its description
    and collection, and stays deleted if it was deleted. A composition that a user made
    under that slug is left alone, and a second slug with the Model id is used.
    """
    groups = model_data.part_groups
    if not groups:
        return
    reserved_slug = _legacy_multipart_slug(model)
    fallback_slug = f"{reserved_slug}-{model.id}"
    aggregate = _generated_composition(
        session, reserved_slug
    ) or _generated_composition(session, fallback_slug)
    if aggregate is None:

        def taken(slug: str) -> bool:
            return (
                session.exec(
                    select(MultipartModel.id).where(MultipartModel.slug == slug)
                ).first()
                is not None
            )

        aggregate = MultipartModel(
            name=f"{model.name} (Parts)",
            slug=storage.ensure_unique_slug(
                fallback_slug if taken(reserved_slug) else reserved_slug,
                taken,
                max_length=column_length(MultipartModel.slug),
            ),
            description=model.description,
            collection_id=model.collection_id,
            created_by=user.id,
        )
    aggregate.updated_by = user.id
    session.add(aggregate)
    session.flush()

    if aggregate.deleted_at is not None:
        return
    assert aggregate.id is not None
    old_parts = session.exec(
        select(MultipartPart).where(MultipartPart.multipart_model_id == aggregate.id)
    ).all()
    for old_part in old_parts:
        old_choices = session.exec(
            select(MultipartModelChoice).where(
                MultipartModelChoice.multipart_part_id == old_part.id
            )
        ).all()
        for old_choice in old_choices:
            session.delete(old_choice)
        session.delete(old_part)
    session.flush()
    _materialize_legacy_parts(session, aggregate, groups, source_models, source_files)


def _materialize_legacy_parts(
    session: Session,
    aggregate: MultipartModel,
    groups: list[PortablePartGroup],
    source_models: dict[int, Model],
    source_files: dict[int | None, File],
) -> None:
    for part_order, group in enumerate(groups):
        part_name = " ".join(group.name.split())
        part = MultipartPart(
            multipart_model_id=aggregate.id,
            name=part_name,
            name_key=part_name.casefold(),
            sort_order=part_order,
        )
        session.add(part)
        session.flush()
        assert part.id is not None
        for choice_order, option in enumerate(group.options):
            source_file = (
                source_files.get(option.artifact_source_id)
                if option.artifact_source_id is not None
                else None
            )
            member = (
                source_models.get(option.model_source_id)
                if option.model_source_id is not None
                else source_file and session.get(Model, source_file.model_id)
            )
            if member is None or member.id is None:
                continue
            kwargs: dict[str, object] = {
                "multipart_model_id": aggregate.id,
                "multipart_part_id": part.id,
                "model_id": member.id,
                "sort_order": choice_order,
            }
            if hasattr(MultipartModelChoice, "source_file_id"):
                kwargs["source_file_id"] = source_file.id if source_file else None
            if hasattr(MultipartModelChoice, "label"):
                kwargs["label"] = option.name
            session.add(MultipartModelChoice(**kwargs))
    session.flush()
