"""Restoring the standalone multipart compositions of an archive.

Owns the decision between a retry and a new composition. A slug can be edited, so an
equal slug is not proof that a row came from this archive: only a composition with the
same content counts as already imported. Anything else is added beside it under a
unique slug, and an existing composition is never replaced.

Each composition commits once, with its tags, parts, choices, cover and star, so a
malformed part never leaves an empty composition behind.
"""

from __future__ import annotations

from typing import Any

from sqlmodel import Session, delete, select

from app.db.models import (
    Collection,
    File,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartModelTagLink,
    MultipartPart,
    User,
)
from app.db.text_bounds import column_length
from app.modules.library import taxonomy
from app.modules.storage import storage


def import_compositions(
    session: Session,
    compositions: list[dict[str, Any]],
    user: User,
    source_models: dict[int, Model],
    source_files: dict[int, File],
) -> None:
    """Restore each composition over the Models and files the archive brought."""
    for aggregate_data in compositions:
        collection = (
            taxonomy.resolve_or_create_collection(
                session, aggregate_data.get("collection") or ""
            )
            if aggregate_data.get("collection")
            else None
        )
        imported_slug = storage.slugify(str(aggregate_data["slug"]))
        if not imported_slug:
            imported_slug = "multipart-model"
        existing = session.exec(
            select(MultipartModel).where(MultipartModel.slug == imported_slug)
        ).first()
        if (
            existing is not None
            and existing.deleted_at is None
            and _portable_aggregate_matches(
                session, existing, aggregate_data, source_models, source_files
            )
        ):
            if aggregate_data.get("starred") and _star(session, user, existing.id):
                session.commit()
            continue
        aggregate = _create_composition(
            session, aggregate_data, imported_slug, collection, user
        )
        aggregate_id = int(aggregate.id)
        used_models = _replace_parts(
            session, aggregate_id, aggregate_data, source_models, source_files
        )
        cover_source_id = aggregate_data.get("cover_model_source_id")
        cover_model = (
            source_models.get(cover_source_id) if cover_source_id is not None else None
        )
        aggregate.cover_model_id = (
            int(cover_model.id)
            if cover_model is not None
            and cover_model.id is not None
            and cover_model.id in used_models
            else None
        )
        aggregate.cover_image_url = aggregate_data.get("cover_image_url")
        if aggregate_data.get("starred"):
            _star(session, user, aggregate_id)
        session.commit()


def _star(session: Session, user: User, aggregate_id: int | None) -> bool:
    """Stage the user's star, and return whether it was missing."""
    starred = session.exec(
        select(MultipartModelStar).where(
            MultipartModelStar.user_id == user.id,
            MultipartModelStar.multipart_model_id == aggregate_id,
        )
    ).first()
    if starred is not None:
        return False
    session.add(
        MultipartModelStar(
            user_id=int(user.id),
            multipart_model_id=int(aggregate_id),
        )
    )
    return True


def _create_composition(
    session: Session,
    aggregate_data: dict[str, Any],
    imported_slug: str,
    collection: Collection | None,
    user: User,
) -> MultipartModel:
    """Stage a composition under a free slug, with its tags and without a commit."""
    _forget_orphaned_parts(session)
    aggregate_slug = storage.ensure_unique_slug(
        imported_slug,
        lambda value: (
            session.exec(
                select(MultipartModel.id).where(MultipartModel.slug == value)
            ).first()
            is not None
        ),
        max_length=column_length(MultipartModel.slug),
    )
    aggregate = MultipartModel(
        name=aggregate_data["name"],
        slug=aggregate_slug,
        description=aggregate_data.get("description"),
        cover_image_url=aggregate_data.get("cover_image_url"),
        collection_id=collection.id if collection else None,
        created_by=user.id,
        updated_by=user.id,
    )
    session.add(aggregate)
    session.flush()
    aggregate_tags = taxonomy.resolve_or_create_tags_in_transaction(
        session, aggregate_data.get("tags", [])
    )
    for tag in aggregate_tags:
        session.add(
            MultipartModelTagLink(
                multipart_model_id=int(aggregate.id), tag_id=int(tag.id)
            )
        )
    return aggregate


def _forget_orphaned_parts(session: Session) -> None:
    """Expunge the parts and choices of compositions that no longer exist.

    A caller may have deleted a composition in this session while its parts stay in the
    identity map. SQLite can give their ids to the rows inserted next, which would
    cause replacement warnings and stale reads.
    """
    for identity in list(session.identity_map.values()):
        if not isinstance(identity, (MultipartModelChoice, MultipartPart)):
            continue
        owner_id = identity.__dict__.get("multipart_model_id")
        if owner_id is None:
            session.expunge(identity)
            continue
        if session.get(MultipartModel, owner_id) is None:
            session.expunge(identity)


def _replace_parts(
    session: Session,
    aggregate_id: int,
    aggregate_data: dict[str, Any],
    source_models: dict[int, Model],
    source_files: dict[int, File],
) -> set[int]:
    """Stage the parts and choices, and return the ids of the Models they use.

    A part whose choices all point outside the import is left out.
    """
    session.exec(
        delete(MultipartModelChoice).where(
            MultipartModelChoice.multipart_model_id == aggregate_id
        )
    )
    session.exec(
        delete(MultipartPart).where(MultipartPart.multipart_model_id == aggregate_id)
    )
    session.flush()
    used_models: set[int] = set()
    for part_order, part_data in enumerate(aggregate_data.get("parts", [])):
        choice_rows = _choice_rows(part_data, source_models, source_files, used_models)
        if not choice_rows:
            continue
        part_row = MultipartPart(
            multipart_model_id=aggregate_id,
            name=part_data["name"],
            name_key=part_data["name"].casefold(),
            sort_order=part_order,
        )
        session.add(part_row)
        session.flush()
        assert part_row.id is not None
        for model_order, (model_id, source_file_id, label) in enumerate(choice_rows):
            kwargs: dict[str, object] = {
                "multipart_model_id": aggregate_id,
                "multipart_part_id": part_row.id,
                "model_id": model_id,
                "sort_order": model_order,
            }
            if hasattr(MultipartModelChoice, "source_file_id"):
                kwargs["source_file_id"] = source_file_id
            if hasattr(MultipartModelChoice, "label"):
                kwargs["label"] = label
            session.add(MultipartModelChoice(**kwargs))
            used_models.add(model_id)
    return used_models


def _choice_rows(
    part_data: dict[str, Any],
    source_models: dict[int, Model],
    source_files: dict[int, File],
    used_models: set[int],
) -> list[tuple[int, int | None, str | None]]:
    """Resolve the choices of one part to Model ids, file ids and labels.

    The first standalone archives carried only Model ids, and a Model could appear once
    in the whole composition. ``used_models`` holds those that earlier parts took.
    """
    choice_rows: list[tuple[int, int | None, str | None]] = []
    explicit_choices = part_data.get("choices")
    if explicit_choices is not None:
        for choice in explicit_choices:
            source_model = source_models.get(choice["model_source_id"])
            source_file = (
                source_files.get(choice["artifact_source_id"])
                if choice.get("artifact_source_id") is not None
                else None
            )
            if source_model is None or source_model.id is None:
                continue
            if choice.get("artifact_source_id") is not None and source_file is None:
                continue
            choice_rows.append(
                (
                    int(source_model.id),
                    int(source_file.id)
                    if source_file and source_file.id is not None
                    else None,
                    choice.get("label"),
                )
            )
    else:
        for source_id in part_data.get("model_source_ids", []):
            source_model = source_models.get(source_id)
            if (
                source_model is not None
                and source_model.id is not None
                and source_model.id not in used_models
            ):
                choice_rows.append((int(source_model.id), None, None))
    return choice_rows


def _portable_aggregate_matches(
    session: Session,
    aggregate: MultipartModel,
    aggregate_data: dict[str, Any],
    source_models: dict[int, Model],
    source_files: dict[int, File],
) -> bool:
    """Check an existing slug before allowing an archive replacement.

    Slugs are user-editable, so a matching slug is not proof that a row came
    from this archive.  Compare the complete imported composition first; a
    mismatch is handled as an additive import with a unique slug.
    """
    if aggregate.name != aggregate_data.get(
        "name"
    ) or aggregate.description != aggregate_data.get("description"):
        return False
    if aggregate.cover_image_url != aggregate_data.get("cover_image_url"):
        return False
    cover_source_id = aggregate_data.get("cover_model_source_id")
    expected_cover = (
        source_models.get(cover_source_id) if cover_source_id is not None else None
    )
    if aggregate.cover_model_id != (
        expected_cover.id if expected_cover is not None else None
    ):
        return False
    parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == aggregate.id)
        .order_by(MultipartPart.sort_order.asc())  # type: ignore[attr-defined]
    ).all()
    portable_parts = aggregate_data.get("parts", [])
    if len(parts) != len(portable_parts):
        return False
    for part, part_data in zip(parts, portable_parts, strict=True):
        if part.name != part_data.get("name"):
            return False
        choices = session.exec(
            select(MultipartModelChoice)
            .where(MultipartModelChoice.multipart_part_id == part.id)
            .order_by(MultipartModelChoice.sort_order.asc())  # type: ignore[attr-defined]
        ).all()
        expected: list[tuple[int, int | None, str | None]] = []
        if part_data.get("choices") is not None:
            for choice in part_data["choices"]:
                model = source_models.get(choice["model_source_id"])
                source_file = (
                    source_files.get(choice["artifact_source_id"])
                    if choice.get("artifact_source_id") is not None
                    else None
                )
                if model is None or model.id is None:
                    return False
                expected.append(
                    (
                        int(model.id),
                        int(source_file.id)
                        if source_file is not None and source_file.id is not None
                        else None,
                        choice.get("label"),
                    )
                )
        else:
            for source_id in part_data.get("model_source_ids", []):
                model = source_models.get(source_id)
                if model is None or model.id is None:
                    return False
                expected.append((int(model.id), None, None))
        actual = [
            (
                int(choice.model_id),
                getattr(choice, "source_file_id", None),
                getattr(choice, "label", None),
            )
            for choice in choices
        ]
        if actual != expected:
            return False
    return True
