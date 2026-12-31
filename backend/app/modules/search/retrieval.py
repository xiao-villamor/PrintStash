"""Bounded authorized lexical and semantic retrieval with per-leg evidence."""

from __future__ import annotations

import hashlib
import json
import re
import struct
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlencode

from printstash_core.inference import EmbeddingError, EmbeddingInput
from printstash_core.search.folding import fold, fold_with_offsets
from printstash_core.search.fusion import FusedMatch, RankedLeg, fuse
from printstash_core.search.lexical import query_terms
from printstash_core.search.passages import SearchSubject, SubjectType
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import Collection, File, SearchPassage, User
from app.modules.library.model_views.listing import read_items_by_ids
from app.modules.library.model_views.pagination import ordered_ids
from app.modules.search import (
    configuration,
    cursors,
    model_query,
    semantic,
    structured,
    visual_sources,
)
from app.modules.search.access import in_set, visible_passage_ids
from app.modules.search.dependencies import SUBJECT_MODELS
from app.modules.search.lexical_index import capability
from app.modules.search.lexical_query import (
    concept_candidates,
    name_candidates,
    ordered_passages,
)
from app.modules.search.query_context import LegResult, SemanticLeg
from app.modules.search.revision_matches import past_revision_matches
from app.schemas.inference import SearchSettings
from app.schemas.models import ModelFilters, ModelSort
from app.schemas.search import SearchEvidence, SearchResponse, SearchResult

MAX_CANDIDATES = 2048
_SUBJECT_PAGES = {
    SubjectType.MODEL: "/models",
    SubjectType.DOCUMENT: "/documents",
    SubjectType.MULTIPART_MODEL: "/multipart-models",
}


def evidence(passage: SearchPassage, query: str) -> SearchEvidence:
    tokens = query_terms(query)
    fields = (
        ("title", passage.title),
        ("tags", passage.tags_text),
        ("text", passage.text),
    )
    field, content = next(
        (
            (name, text)
            for name, text in fields
            if any(token in fold(text) for token in tokens)
        ),
        fields[-1],
    )
    pattern = (
        re.compile("|".join(re.escape(token) for token in tokens)) if tokens else None
    )
    folded, offsets = fold_with_offsets(content)
    match = pattern.search(folded) if pattern else None
    start = max(0, offsets[match.start()] - 80) if match else 0
    excerpt = content[start : start + 240]
    folded, offsets = fold_with_offsets(excerpt)
    edges = [*offsets, len(excerpt)]
    ranges = (
        [
            (edges[match.start()], edges[match.end()])
            for match in pattern.finditer(folded)
        ][:32]
        if pattern
        else []
    )
    return SearchEvidence(field=field, text=excerpt, ranges=ranges)


def _current_user(
    session: Session, user_id: int | None, auth_version: int
) -> tuple[User, int]:
    user = session.get(User, user_id, populate_existing=True)
    if (
        user_id is None
        or user is None
        or not user.is_active
        or user.auth_version != auth_version
    ):
        raise OperationError("search_user_required")
    return user, user_id


@dataclass(frozen=True)
class _SearchPlan:
    types: tuple[SubjectType, ...]
    legs: tuple[str, ...]
    instant: bool
    filters: ModelFilters | None
    sort: ModelSort
    image: EmbeddingInput | None
    source_model_id: int | None

    @property
    def text_query(self) -> bool:
        return self.image is None and self.source_model_id is None

    def dense_query(
        self, session: Session, user: User, query: str
    ) -> str | EmbeddingInput | model_query.ModelQuery:
        if self.source_model_id is None:
            return self.image if self.image is not None else query
        try:
            model_query.require_visible(session, user, self.source_model_id)
        except EmbeddingError:
            raise OperationError(
                "search_model_unavailable", kind=ErrorKind.NOT_FOUND
            ) from None
        return model_query.ModelQuery(self.source_model_id)

    def registered_legs(
        self, session: Session, settings: SearchSettings
    ) -> tuple[SemanticLeg, ...]:
        return tuple(
            leg
            for leg in semantic.registry(session, settings)
            if leg.name in self.legs
            and (self.image is None or leg.space.profile in visual_sources.PROFILES)
        )

    def cursor_scope(
        self, settings: SearchSettings
    ) -> tuple[str | tuple[str, ...] | float | None, ...]:
        return (
            "name-concepts-short-query-v1",
            tuple(sorted(kind.value for kind in self.types)),
            tuple(sorted(self.legs)),
            self.instant,
            settings.rrf_k,
            settings.lexical_weight,
            settings.lexical_backend,
            settings.sparse_expansion_enabled,
            settings.sparse_model_id,
            settings.local_models_enabled,
            json.dumps(self.filters.model_dump(mode="json"), sort_keys=True)
            if self.filters is not None
            else None,
            self.sort.value,
        )

    def retrieve(
        self,
        session: Session,
        user_id: int,
        auth_version: int,
        dense_query: str | EmbeddingInput | model_query.ModelQuery,
        active: tuple[SemanticLeg, ...],
    ) -> list[LegResult]:
        return [
            semantic.retrieve(
                session,
                user_id,
                auth_version,
                dense_query,
                leg,
                types=self.types,
                filters=self.filters,
            )
            for leg in active
        ]


@dataclass(frozen=True)
class ResultTarget:
    name: str
    href: str


def _result_targets(
    session: Session, subjects: list[SearchSubject]
) -> dict[SearchSubject, ResultTarget]:
    """Name and link one page of results with a single read per Subject type."""
    ids: dict[SubjectType, list[int]] = {}
    for subject in subjects:
        ids.setdefault(subject.subject_type, []).append(subject.subject_id)
    targets = {}
    for kind, subject_ids in ids.items():
        if kind is SubjectType.COLLECTION:
            for id, name, path in session.exec(
                select(Collection.id, Collection.name, Collection.path).where(
                    col(Collection.id).in_(subject_ids)
                )
            ).all():
                targets[SearchSubject(kind, id)] = ResultTarget(
                    name, "/?" + urlencode({"c": path})
                )
            continue
        table = SUBJECT_MODELS[kind]
        for id, name in session.exec(
            select(table.id, table.name).where(col(table.id).in_(subject_ids))
        ).all():
            targets[SearchSubject(kind, id)] = ResultTarget(
                name, f"{_SUBJECT_PAGES[kind]}/{id}"
            )
    return targets


def search(
    session: Session,
    user: User,
    query: str,
    *,
    mode: str = "hybrid",
    limit: int = 30,
    cursor: str | None = None,
    types: tuple[SubjectType, ...] = tuple(SubjectType),
    legs: tuple[str, ...] = (
        "lexical",
        "semantic_text",
        "thumbnail",
        "multiview",
        "point_cloud",
    ),
    instant: bool = False,
    image: EmbeddingInput | None = None,
    source_model_id: int | None = None,
    filters: ModelFilters | None = None,
    sort: ModelSort = ModelSort.RELEVANCE,
) -> SearchResponse:
    if not 1 <= limit <= 100:
        raise ValueError("search_page_limit")
    query_terms(query)
    structured.validate(user, filters)
    if sort != ModelSort.RELEVANCE and filters is None:
        filters = ModelFilters()
    private_query_key = query
    if image is not None:
        if image.modality != "image" or image.rgb is None:
            raise ValueError("search_image_required")
        private_query_key = (
            "image:"
            + hashlib.sha256(
                struct.pack("!HH", image.width, image.height) + image.rgb
            ).hexdigest()
        )
    user_id, auth_version = user.id, user.auth_version
    user, user_id = _current_user(session, user_id, auth_version)
    plan = _SearchPlan(types, legs, instant, filters, sort, image, source_model_id)
    dense_query = plan.dense_query(session, user, query)
    settings = configuration.settings(session)
    degraded = []
    active = ()
    if mode == "hybrid" and not instant:
        try:
            active = plan.registered_legs(session, settings)
        except ValueError, TypeError:
            degraded.append("search_semantic_unavailable")
    if image is not None and not active:
        degraded.append("search_visual_unavailable")
    source_fingerprint = None
    if source_model_id is not None:
        source_fingerprint = model_query.fingerprint(
            session, user, source_model_id, active, types
        )
        private_query_key = f"model:{source_model_id}:{source_fingerprint}"
    active = tuple(semantic.for_query(leg, settings, dense_query) for leg in active)
    generations = tuple(leg.generation_id for leg in active)
    scope = plan.cursor_scope(settings)

    def cursor_context(actor: User) -> str:
        query_context = (
            *scope,
            tuple((leg.name, leg.floor, leg.weight) for leg in active),
        )
        return cursors.context_key(
            user_id,
            private_query_key,
            mode,
            generations,
            scope=(semantic.authorization_context(session, actor), query_context),
        )

    context = cursor_context(user)
    offset = cursors.decode(cursor, context, generations=generations) if cursor else 0

    dense = (
        plan.retrieve(session, user_id, auth_version, dense_query, active)
        if query.strip() or image is not None or source_model_id is not None
        else []
    )
    if any(result.error_code == "search_generation_changed" for result in dense):
        # A cutover can win between registry lookup and the lease UPDATE. No
        # inference ran for that leg. Admit once against the new active set;
        # an existing page cursor must restart instead of mixing generations.
        if cursor:
            raise OperationError("search_cursor_expired", kind=ErrorKind.CONFLICT)
        session.rollback()
        session.expire_all()
        active = plan.registered_legs(session, configuration.settings(session))
        active = tuple(semantic.for_query(leg, settings, dense_query) for leg in active)
        generations = tuple(leg.generation_id for leg in active)
        dense = plan.retrieve(session, user_id, auth_version, dense_query, active)
    # End the inference/read transaction before the canonical visibility pass.
    if dense:
        session.rollback()
        session.expire_all()
    user, _ = _current_user(session, user_id, auth_version)
    if source_model_id is not None:
        try:
            current_source = model_query.fingerprint(
                session, user, source_model_id, active, types
            )
        except EmbeddingError:
            raise OperationError(
                "search_model_unavailable", kind=ErrorKind.NOT_FOUND
            ) from None
        if current_source != source_fingerprint:
            raise OperationError("search_model_index_pending", kind=ErrorKind.CONFLICT)
    if not configuration.settings(session).enabled:
        dense = []
    ranked = _rank_results(session, user, query, plan, settings, dense, degraded)
    items = ranked.page(session, user, query, offset, limit)
    # New cursors describe the final authorization state. An old cursor cannot
    # survive a grant, filter, user, query or generation change unnoticed.
    context = cursor_context(user)
    ready = any(result.available for result in dense)
    return SearchResponse(
        items=items,
        next_cursor=cursors.encode(context, offset + limit, generations=generations)
        if len(ranked.matches) > offset + limit
        else None,
        lexical_backend=ranked.backend,
        degraded=list(dict.fromkeys(degraded)),
        legs=ranked.legs,
        semantic_ready=ready,
        generations=list(generations),
        truncated=ranked.truncated,
        outcome="results"
        if items
        else "no_strong_matches"
        if any(result.weak_matches for result in dense)
        else "no_results",
        leg_errors={
            result.leg.name: result.error_code for result in dense if result.error_code
        },
    )


def _visual_subjects(
    session: Session, user: User, result: LegResult, filters: ModelFilters | None
) -> tuple[SearchSubject, ...]:
    current = {
        (file.model_id, file.id, file.sha256)
        for file in session.exec(
            select(File).where(
                col(File.id).in_([match[1] for match in result.visual_matches]),
                col(File.id).in_(visual_sources.eligible(session, user)),
                *(
                    [
                        col(File.model_id).in_(
                            structured.model_ids(session, user, filters)
                        )
                    ]
                    if filters is not None
                    else []
                ),
            )
        ).all()
    }
    return tuple(
        SearchSubject(SubjectType.MODEL, model_id)
        for model_id, file_id, digest in result.visual_matches
        if (model_id, file_id, digest) in current
    )


@dataclass(frozen=True)
class _RankedResults:
    matches: list[FusedMatch]
    evidence_by_subject: dict[tuple[SearchSubject, str], SearchPassage]
    legs: list[str]
    backend: Literal["fts5", "postgres_bm25", "ranked_like"]
    truncated: bool

    def page(
        self, session: Session, user: User, query: str, offset: int, limit: int
    ) -> list[SearchResult]:
        selected = self.matches[offset : offset + limit]
        model_ids = [
            match.subject.subject_id
            for match in selected
            if match.subject.subject_type is SubjectType.MODEL
        ]
        model_views = {
            row.id: row for row in read_items_by_ids(session, user, model_ids)
        }
        targets = _result_targets(session, [match.subject for match in selected])
        revisions = past_revision_matches(session, list(model_views), query)
        items = []
        for match in selected:
            subject = match.subject
            kind = subject.subject_type
            target = targets.get(subject)
            if target is None or (
                kind is SubjectType.MODEL and subject.subject_id not in model_views
            ):
                continue
            items.append(
                SearchResult(
                    subject_type=kind,
                    subject_id=subject.subject_id,
                    name=target.name,
                    href=target.href,
                    evidence=[
                        SearchEvidence(leg=name, field="filters", text="")
                        if name == "filters"
                        else SearchEvidence(leg=name, field="visual", text="")
                        if name in visual_sources.PROFILES
                        else evidence(
                            self.evidence_by_subject[(subject, name)], query
                        ).model_copy(update={"leg": name})
                        for name in match.legs
                    ],
                    model=model_views.get(subject.subject_id)
                    if kind is SubjectType.MODEL
                    else None,
                    matched_revision=revisions.get(subject.subject_id)
                    if kind is SubjectType.MODEL
                    else None,
                )
            )
        return items


def _rank_results(
    session: Session,
    user: User,
    query: str,
    plan: _SearchPlan,
    settings: SearchSettings,
    dense: list[LegResult],
    degraded: list[str],
) -> _RankedResults:
    filters, sort = plan.filters, plan.sort
    backend = (
        "ranked_like"
        if settings.lexical_backend == "ranked_like"
        else capability(session)
    )
    allowed = visible_passage_ids(session, user).where(
        in_set(SearchPassage.subject_type, [kind.value for kind in plan.types])
    )
    allowed = structured.passages(allowed, session, user, filters)
    try:
        with session.begin_nested():
            ranks = (
                session.exec(
                    ordered_passages(
                        session,
                        query,
                        allowed,
                        limit=MAX_CANDIDATES,
                        force_like=backend == "ranked_like",
                    )
                ).all()
                if plan.text_query
                else []
            )
    except DBAPIError:
        ranks = session.exec(
            ordered_passages(
                session, query, allowed, limit=MAX_CANDIDATES, force_like=True
            )
        ).all()
        backend = "ranked_like"
        degraded.append("search_fts_unavailable")
    named = {}
    concepts = ()
    if plan.text_query and not plan.instant:
        named = name_candidates(session, query, allowed, limit=MAX_CANDIDATES)
        concepts = concept_candidates(session, query, allowed, limit=MAX_CANDIDATES)
    # Lexical stays present when AI is disabled or a semantic leg fails.
    ranked_ids = {
        "lexical": tuple(
            dict.fromkeys([*named, *(id for id, _score in ranks), *concepts])
        )[:MAX_CANDIDATES]
    }
    weights = {"lexical": settings.lexical_weight}
    for result in dense:
        if result.degraded:
            degraded.append(result.degraded)
        if result.available:
            ranked_ids[result.leg.name] = result.passages
            weights[result.leg.name] = result.leg.weight
    ids = list(dict.fromkeys(id for values in ranked_ids.values() for id in values))
    passages = {}
    if ids:
        passages = {
            row.id: row
            for row in session.scalars(
                allowed.with_only_columns(SearchPassage).where(
                    col(SearchPassage.id).in_(ids)
                )
            )
        }
    evidence_by_subject: dict[tuple[SearchSubject, str], SearchPassage] = {}
    rank_lists = []
    for name, passage_ids in ranked_ids.items():
        subjects = []
        for id in passage_ids:
            passage = passages.get(id)
            if passage is None:
                continue
            subject = SearchSubject(
                SubjectType(passage.subject_type), passage.subject_id
            )
            subjects.append(subject)
            evidence_by_subject.setdefault((subject, name), passage)
        rank_lists.append(RankedLeg(name, tuple(subjects), weights[name]))
    for result in dense:
        if not result.visual_matches:
            continue
        visual = _visual_subjects(session, user, result, filters)
        rank_lists = [leg for leg in rank_lists if leg.name != result.leg.name]
        rank_lists.append(RankedLeg(result.leg.name, visual, result.leg.weight))
    filtered_truncated = False
    if (
        filters is not None
        and not query.strip()
        and plan.text_query
        and SubjectType.MODEL in plan.types
    ):
        baseline = ordered_ids(session, user, filters, sort, limit=MAX_CANDIDATES + 1)
        filtered_truncated = len(baseline) > MAX_CANDIDATES
        rank_lists = [
            RankedLeg(
                "filters",
                tuple(
                    SearchSubject(SubjectType.MODEL, id)
                    for id in baseline[:MAX_CANDIDATES]
                ),
                1,
            )
        ]
    matches = fuse(tuple(rank_lists), k=settings.rrf_k)
    name_strength = {
        SearchSubject(
            SubjectType(passages[id].subject_type), passages[id].subject_id
        ): strength
        for id, strength in named.items()
        if id in passages
    }
    fused = sorted(matches, key=lambda match: -name_strength.get(match.subject, 0))
    filtered_truncated = filtered_truncated or len(fused) > MAX_CANDIDATES
    fused = fused[:MAX_CANDIDATES]
    if sort != ModelSort.RELEVANCE and fused:
        order = ordered_ids(
            session,
            user,
            filters or ModelFilters(),
            sort,
            ids=[match.subject.subject_id for match in fused],
            limit=MAX_CANDIDATES,
        )
        positions = {id: index for index, id in enumerate(order)}
        fused = sorted(
            (match for match in fused if match.subject.subject_id in positions),
            key=lambda match: positions[match.subject.subject_id],
        )
    if backend not in ("fts5", "postgres_bm25", "ranked_like"):
        raise ValueError("search_lexical_backend_invalid")
    return _RankedResults(
        matches=fused,
        evidence_by_subject=evidence_by_subject,
        legs=list(ranked_ids),
        backend=backend,
        truncated=filtered_truncated
        or len(ranks) == MAX_CANDIDATES
        or len(named) == MAX_CANDIDATES
        or len(concepts) == MAX_CANDIDATES
        or any(result.truncated for result in dense),
    )
