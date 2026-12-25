"""Portable library search and effective-tag selection.

Tags can be attached directly to a Model, inherited from any live ancestor
Collection, or attached to a live Artifact.  This module owns that definition so
the browse query and taxonomy counts cannot drift apart.
"""

from __future__ import annotations

from sqlalchemy import and_, func, or_, union_all
from sqlalchemy.orm import aliased
from sqlmodel import col, select

from app.db.models import (
    Collection,
    CollectionTagLink,
    File,
    FileTagLink,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ModelTagLink,
    Tag,
)
from app.db.scopes import live


def _escaped_like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _tagged_collections():
    """``(tag_id, collection_id)`` for live tagged Collections and all below them."""
    tagged_collection = aliased(Collection)
    descendant = aliased(Collection)

    # Start with tagged collections, then follow indexed parent links. Joining
    # every Model's materialised path against every possible ancestor makes an
    # empty tag list quadratic in the library size on SQLite.
    # Let SQLAlchemy name each CTE so text and tag filters can share a statement.
    tagged_descendants = (
        select(
            col(CollectionTagLink.tag_id).label("tag_id"),
            col(tagged_collection.id).label("collection_id"),
        )
        .join(
            tagged_collection,
            col(tagged_collection.id) == CollectionTagLink.collection_id,
        )
        .join(Tag, col(Tag.id) == CollectionTagLink.tag_id)
        .where(live(tagged_collection), live(Tag))
        .cte(recursive=True)
    )
    return tagged_descendants.union(
        select(tagged_descendants.c.tag_id, descendant.id).join(
            descendant, col(descendant.parent_id) == tagged_descendants.c.collection_id
        )
    )


def untagged():
    """Whether the enclosing query's live Model has no live effective tag.

    The complement of ``effective_tag_pairs``, asked per Model, so a page stops
    at its last card instead of listing every association first.
    """
    tagged = _tagged_collections()
    live_collection = aliased(Collection)
    return and_(
        ~select(ModelTagLink.tag_id)
        .join(Tag, col(Tag.id) == ModelTagLink.tag_id)
        .where(ModelTagLink.model_id == Model.id, live(Tag))
        .correlate(Model)
        .exists(),
        ~select(FileTagLink.tag_id)
        .join(File, col(File.id) == FileTagLink.file_id)
        .join(Tag, col(Tag.id) == FileTagLink.tag_id)
        .where(File.model_id == Model.id, live(File), live(Tag))
        .correlate(Model)
        .exists(),
        or_(
            col(Model.collection_id).is_(None),
            col(Model.collection_id).not_in(
                select(live_collection.id)
                .join(tagged, tagged.c.collection_id == live_collection.id)
                .where(live(live_collection))
            ),
        ),
    )


def effective_tag_pairs(visible_collection_ids=None, *, model_scope=None):
    """Return ``(tag_id, model_id)`` for every live effective tag association."""
    model_collection = aliased(Collection)
    tagged_descendants = _tagged_collections()

    direct = (
        select(
            col(ModelTagLink.tag_id).label("tag_id"),
            col(ModelTagLink.model_id).label("model_id"),
        )
        .join(Model, col(Model.id) == ModelTagLink.model_id)
        .join(Tag, col(Tag.id) == ModelTagLink.tag_id)
        .where(live(Model), live(Tag))
    )
    artifact = (
        select(
            col(FileTagLink.tag_id).label("tag_id"),
            col(File.model_id).label("model_id"),
        )
        .join(File, col(File.id) == FileTagLink.file_id)
        .join(Model, col(Model.id) == File.model_id)
        .join(Tag, col(Tag.id) == FileTagLink.tag_id)
        .where(live(File), live(Model), live(Tag))
    )
    collection = (
        select(
            tagged_descendants.c.tag_id.label("tag_id"),
            col(Model.id).label("model_id"),
        )
        .join(
            model_collection,
            col(model_collection.id) == tagged_descendants.c.collection_id,
        )
        .join(Model, col(Model.collection_id) == model_collection.id)
        .where(live(Model), live(model_collection))
    )
    if visible_collection_ids is not None:
        scope = col(Model.collection_id).in_(visible_collection_ids)
        direct = direct.where(scope)
        artifact = artifact.where(scope)
        collection = collection.where(scope)
    if model_scope is not None:
        scope = col(Model.id).in_(model_scope)
        direct = direct.where(scope)
        artifact = artifact.where(scope)
        collection = collection.where(scope)
    return union_all(direct, artifact, collection)


def _text_match_model_ids(query: str):
    pattern = _escaped_like(query)
    tag_pairs = effective_tag_pairs().subquery("search_effective_tags")
    model_collection = aliased(Collection)
    ancestor_collection = aliased(Collection)

    artifacts = select(File.model_id).where(
        live(File),
        col(File.original_filename).ilike(pattern, escape="\\"),
    )
    collections = (
        select(Model.id)
        .select_from(Model)
        .join(model_collection, col(model_collection.id) == Model.collection_id)
        .join(
            ancestor_collection,
            or_(
                col(model_collection.path) == ancestor_collection.path,
                col(model_collection.path).startswith(ancestor_collection.path + "/"),
            ),
        )
        .where(
            live(model_collection),
            live(ancestor_collection),
            or_(
                col(ancestor_collection.name).ilike(pattern, escape="\\"),
                col(ancestor_collection.path).ilike(pattern, escape="\\"),
            ),
        )
    )
    tags = (
        select(tag_pairs.c.model_id)
        .join(Tag, col(Tag.id) == tag_pairs.c.tag_id)
        .where(
            live(Tag),
            or_(
                col(Tag.name).ilike(pattern, escape="\\"),
                col(Tag.slug).ilike(pattern, escape="\\"),
            ),
        )
    )
    provenance_sources = select(ModelProvenanceSource.model_id).where(
        or_(
            col(ModelProvenanceSource.provider).ilike(pattern, escape="\\"),
            col(ModelProvenanceSource.source_item_id).ilike(pattern, escape="\\"),
            col(ModelProvenanceSource.canonical_url).ilike(pattern, escape="\\"),
            col(ModelProvenanceSource.tags_json).ilike(pattern, escape="\\"),
        )
    )
    provenance_fields = (
        select(ModelProvenanceSource.model_id)
        .join(
            ModelProvenanceField,
            col(ModelProvenanceField.provenance_source_id) == ModelProvenanceSource.id,
        )
        .where(
            or_(
                col(ModelProvenanceField.captured_value_json).ilike(
                    pattern, escape="\\"
                ),
                col(ModelProvenanceField.user_value_json).ilike(pattern, escape="\\"),
            )
        )
    )
    return union_all(
        artifacts,
        collections,
        tags,
        provenance_sources,
        provenance_fields,
    )


def apply_library_search(
    stmt, *, query: str | None, tag_slugs: list[str], matches=None
):
    """Apply text and effective-tag filters to a Model select."""
    normalized_query = query.strip() if query else ""
    if normalized_query and matches is not None:
        stmt = stmt.where(col(Model.id).in_(select(matches.c.model_id)))
    elif normalized_query:
        matching_ids = _text_match_model_ids(normalized_query)
        pattern = _escaped_like(normalized_query)
        stmt = stmt.where(
            or_(
                col(Model.name).ilike(pattern, escape="\\"),
                col(Model.description).ilike(pattern, escape="\\"),
                col(Model.source_url).ilike(pattern, escape="\\"),
                col(Model.id).in_(matching_ids),
            )
        )

    slugs = list(
        dict.fromkeys(value.strip().lower() for value in tag_slugs if value.strip())
    )
    if not slugs:
        return stmt
    pairs = effective_tag_pairs().subquery("filtered_effective_tags")
    for slug in slugs:
        matching_ids = (
            select(pairs.c.model_id)
            .join(Tag, col(Tag.id) == pairs.c.tag_id)
            .where(col(Tag.slug) == slug, live(Tag))
        )
        stmt = stmt.where(col(Model.id).in_(matching_ids))
    return stmt


def accessible_tag_counts_stmt(visible_collection_ids=None):
    """Grouped distinct Model counts with optional collection RBAC scope."""
    pairs = effective_tag_pairs(visible_collection_ids).subquery(
        "counted_effective_tags"
    )
    return select(
        pairs.c.tag_id,
        func.count(func.distinct(pairs.c.model_id)).label("model_count"),
    ).group_by(pairs.c.tag_id)
