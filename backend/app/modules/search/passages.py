"""Transactional passage replacement without inference or an implicit commit.

The injected content projection port and reconciliation worker both use the
same replacement operation. Derived lexical/vector consumers retain separate
contracts and never cause inference in the source transaction.
"""

from __future__ import annotations

import json
import secrets
import unicodedata
from dataclasses import dataclass, replace
from itertools import batched
from typing import TypedDict

from printstash_core.search.passages import (
    RECIPE_VERSION,
    SearchSubject,
    SubjectType,
    access_identity,
    render_passages,
)
from printstash_core.search.text_inputs import TextRecipe
from sqlalchemy import insert
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import EmbeddingSpace, IndexGeneration, SubjectCaption
from app.db.models.search import SearchDependency, SearchPassage
from app.db.projections import ContentSource
from app.db.stored_ids import stored_id
from app.modules.search import lexical_index
from app.modules.search.configuration import settings
from app.modules.search.dependencies import extraction_dependencies, model_dependencies
from app.modules.search.invalidation import invalidate_passage
from app.modules.search.sources import (
    SubjectProjection,
    project_models,
    project_subject,
)


class _IndexedContent(TypedDict):
    access_dependencies_json: str
    content_hash: str
    text: str
    truncated: bool
    title: str
    tags_text: str


@dataclass(frozen=True)
class PassageChanges:
    inserted: int = 0
    updated: int = 0
    removed: int = 0


@dataclass(frozen=True)
class PreparedSubject:
    """What a Subject's content projects to, read before the writer is taken.

    Reading a Subject's content and its dependencies is most of the reading a
    replacement does and none of its writing. A stale preparation is safe only
    for a caller whose later work re-projects the Subject: the projection Job,
    where the change that made it stale left its own request behind.
    """

    projection: SubjectProjection | None
    dependencies: frozenset[ContentSource]


def prepare_subjects(
    session: Session, subjects: tuple[SearchSubject, ...]
) -> tuple[tuple[SearchSubject, PreparedSubject], ...]:
    """Read one bounded projection page without writing."""
    models = project_models(
        session,
        tuple(s.subject_id for s in subjects if s.subject_type is SubjectType.MODEL),
    )
    model_refs = model_dependencies(session, models)
    prepared = []
    for subject in subjects:
        if subject.subject_type is SubjectType.MODEL:
            model = models.get(subject.subject_id)
            value = (
                PreparedSubject(model.projection, model_refs[subject.subject_id])
                if model is not None
                else PreparedSubject(None, frozenset())
            )
        else:
            projection = project_subject(session, subject)
            if projection is None:
                value = PreparedSubject(None, frozenset())
            else:
                refs = extraction_dependencies(session, subject)
                # Tag links may already be gone when a catalog deletion is processed.
                refs.update(
                    ContentSource("tag", tag_id) for tag_id in projection.tag_ids
                )
                value = PreparedSubject(projection, frozenset(refs))
        prepared.append((subject, value))
    return tuple(prepared)


@dataclass(frozen=True)
class PassagePolicy:
    indexing_enabled: bool
    captions_enabled: bool
    versions: frozenset[int]


def passage_policy(session: Session) -> PassagePolicy:
    """Read shared recipe inputs from the writer transaction once per page."""
    versions = {RECIPE_VERSION}
    # A blue/green v2 build needs its passages before inference begins.
    recipes = session.exec(
        select(EmbeddingSpace.recipe_json)
        .join(IndexGeneration, col(IndexGeneration.space_id) == EmbeddingSpace.id)
        .where(
            EmbeddingSpace.profile == "semantic_text",
            col(IndexGeneration.state).in_(("building", "ready", "active")),
        )
    ).all()
    for recipe in recipes:
        try:
            versions.add(TextRecipe(**json.loads(recipe)).passage_version)
        except TypeError, ValueError:
            continue
    search = settings(session)
    return PassagePolicy(
        indexing_enabled=search.enabled,
        captions_enabled=search.captions_enabled,
        versions=frozenset(versions),
    )


def sync_subject(
    session: Session,
    subject: SearchSubject,
    *,
    prepared: PreparedSubject | None = None,
    policy: PassagePolicy | None = None,
) -> PassageChanges:
    """Replace this recipe only; missing/trashed Subjects lose every recipe.

    The caller serializes writes to a Subject and owns commit/rollback. Stable
    passage IDs and hashes let later backfill workers distinguish an indexed
    content edit from unrelated bookkeeping without relying on timestamps.
    ``prepared`` is that Subject's content read earlier by ``prepare_subjects``;
    without it the content is read here, inside the caller's transaction.
    """
    if prepared is None:
        ((_, prepared),) = prepare_subjects(session, (subject,))
    projection = prepared.projection
    dependencies = set(prepared.dependencies)
    previous = session.exec(
        select(SearchDependency).where(
            SearchDependency.subject_type == subject.subject_type.value,
            SearchDependency.subject_id == subject.subject_id,
        )
    ).all()
    for dependency in previous:
        key = ContentSource(dependency.source_kind, dependency.source_id)
        if key in dependencies:
            dependencies.remove(key)
        else:
            session.delete(dependency)
    # A model with many files can add many links at once. No consumer needs
    # their generated IDs, so keep only one batch of parameters in memory.
    for batch in batched(dependencies, 128, strict=False):
        session.connection().execute(
            insert(SearchDependency),
            [
                {
                    "subject_type": subject.subject_type.value,
                    "subject_id": subject.subject_id,
                    "source_kind": dependency.kind,
                    "source_id": dependency.id,
                }
                for dependency in batch
            ],
        )
    statement = select(SearchPassage).where(
        SearchPassage.subject_type == subject.subject_type.value,
        SearchPassage.subject_id == subject.subject_id,
    )
    rows = session.exec(statement).all()
    if projection is None:
        for row in rows:
            invalidate_passage(session, stored_id(row))
            lexical_index.replace(
                session, row, lexical_index.snapshot(row), deleted=True
            )
            session.delete(row)
        session.flush()
        return PassageChanges(removed=len(rows))
    caption = session.exec(
        select(SubjectCaption).where(
            SubjectCaption.subject_type == subject.subject_type.value,
            SubjectCaption.subject_id == subject.subject_id,
        )
    ).first()
    caption_text = caption.text if caption and caption.state != "dismissed" else ""
    if caption and caption.state == "generated" and caption.text:
        from app.modules.search import caption_source

        file = caption_source.source(session, subject)
        if (
            file is None
            or file.id != caption.source_file_id
            or file.sha256 != caption.input_hash
            or caption.recipe != caption_source.RECIPE
        ):
            # Source edits remove obsolete generated claims in the same content
            # transaction, before the bounded sweep schedules replacement work.
            caption.text = ""
            caption_text = ""
            caption.phase = "failed"
            caption.updated_at = utcnow()
            caption.lease_token, caption.lease_expires_at = None, None
            caption.error_code = "caption_source_changed"
            caption.version_token = secrets.token_hex(16)
            session.add(caption)
            session.flush()
    # Periodic reconciliation and direct writes can still repair a missing
    # lexical entry. A routine projection page only indexes lexical changes.
    projecting = policy is not None
    if policy is None:
        policy = passage_policy(session)
    versions = set(policy.versions)
    if (
        caption
        or policy.captions_enabled
        or any(row.recipe_version == 2 for row in rows)
    ):
        versions.add(2)
    latest_version = max(versions)
    previous_latest = max(
        (row.recipe_version for row in rows if row.recipe_version in versions),
        default=None,
    )
    existing = {
        (row.recipe_version, row.visibility_segment_key, row.chunk_index): row
        for row in rows
        if row.recipe_version in versions
    }
    inserted = updated = 0
    for version in sorted(versions):
        for segment in projection.segments:
            segment_key, dependencies_json = access_identity(
                segment.access_dependencies
            )
            content = replace(
                segment.content,
                caption=caption_text if not segment.access_dependencies else "",
            )
            for passage in render_passages(content, recipe_version=version):
                key = (version, segment_key, passage.chunk_index)
                row = existing.pop(key, None)
                old_lexical = lexical_index.snapshot(row) if row is not None else None
                values: _IndexedContent = {
                    "access_dependencies_json": dependencies_json,
                    "content_hash": passage.content_hash,
                    "text": passage.text,
                    "truncated": passage.truncated or segment.truncated,
                    "title": unicodedata.normalize(
                        "NFC", " ".join(content.title.split())
                    )[:4096],
                    "tags_text": unicodedata.normalize(
                        "NFC", " ".join(content.tags[:64])
                    )[:8192],
                }
                if row is None:
                    row = SearchPassage(
                        subject_type=subject.subject_type.value,
                        subject_id=subject.subject_id,
                        visibility_segment_key=segment_key,
                        chunk_index=passage.chunk_index,
                        recipe_version=version,
                        source_updated_at=projection.source_updated_at,
                        **values,
                    )
                    inserted += 1
                elif any(
                    getattr(row, field) != value for field, value in values.items()
                ):
                    invalidate_passage(session, stored_id(row))
                    for field, value in values.items():
                        setattr(row, field, value)
                    row.updated_at = utcnow()
                    updated += 1
                row.source_updated_at = projection.source_updated_at
                session.add(row)
                deleted = version != latest_version
                if (
                    not projecting
                    or old_lexical is None
                    or old_lexical != lexical_index.snapshot(row)
                    or deleted != (version != previous_latest)
                ):
                    lexical_index.replace(session, row, old_lexical, deleted=deleted)
    for row in existing.values():
        invalidate_passage(session, stored_id(row))
        lexical_index.replace(session, row, lexical_index.snapshot(row), deleted=True)
        session.delete(row)
    session.flush()
    if (inserted or updated) and (not projecting or policy.indexing_enabled):
        # A disabled IndexSource cannot claim work. Keep the passages durable
        # and skip the wake-up on each projection page. Enabling search and
        # finishing the projection both nudge the index. Direct edits keep
        # their own notification after commit.
        from app.db.models import JobKind
        from app.modules.work.submission import nudge_after_commit

        nudge_after_commit(session, JobKind.SEARCH_INDEX)
    return PassageChanges(inserted=inserted, updated=updated, removed=len(existing))
