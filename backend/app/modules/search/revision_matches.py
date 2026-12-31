"""Which past Revision of a Model holds the words its current one lacks."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from printstash_core.search.folding import fold
from printstash_core.search.lexical import query_terms
from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session as SASession
from sqlmodel import Session, col, select

from app.db.models import File, FileType, Model
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.schemas.search import MatchedRevision


@dataclass(frozen=True)
class _Revision:
    file_id: int
    version_id: int
    recommended: bool
    label: str | None
    number: int
    words: str


def _revisions(session: SASession, model_ids: list[int]) -> dict[int, list[_Revision]]:
    """The live Revisions of each Model, oldest first, numbered per Design Version."""
    revisions: dict[int, list[_Revision]] = defaultdict(list)
    counts: Counter[int] = Counter()
    for file_id, model_id, version_id, recommended, label, *words in session.execute(
        sa_select(
            col(File.id),
            col(File.model_id),
            col(File.design_version_id),
            col(File.is_recommended),
            col(File.revision_label),
            col(File.revision_label),
            col(File.revision_notes),
            col(File.original_filename),
        )
        .where(
            col(File.model_id).in_(model_ids),
            live(File),
            col(File.file_type) == FileType.GCODE,
        )
        .order_by(col(File.version), col(File.id))
    ):
        assert file_id is not None
        counts[version_id] += 1
        revisions[model_id].append(
            _Revision(
                file_id,
                version_id,
                recommended,
                label,
                counts[version_id],
                fold("\n".join(word for word in words if word)),
            )
        )
    return revisions


def _current(model: Model, revisions: list[_Revision]) -> _Revision | None:
    active = [
        revision
        for revision in revisions
        if revision.version_id == model.active_design_version_id
    ]
    recommended = (revision for revision in active if revision.recommended)
    return next(recommended, active[-1] if active else None)


def _match(
    model: Model, revisions: list[_Revision], terms: tuple[str, ...]
) -> MatchedRevision | None:
    current = _current(model, revisions)
    shown = fold(f"{model.name}\n{model.description or ''}")
    if current is not None:
        shown = f"{shown}\n{current.words}"
    missing = [term for term in terms if term not in shown]
    held, position = max(
        (sum(term in revision.words for term in missing), position)
        for position, revision in enumerate(revisions)
    )
    if not held:
        return None
    revision = revisions[position]
    return MatchedRevision(
        file_id=revision.file_id,
        number=revision.number,
        label=revision.label,
        href=f"/models/{model.id}?tab=revisions&revision={revision.file_id}",
    )


def past_revision_matches(
    session: Session, model_ids: list[int], query: str
) -> dict[int, MatchedRevision]:
    terms = query_terms(query)
    if not terms or not model_ids:
        return {}
    revisions = _revisions(session, model_ids)
    matches = {}
    for model in session.exec(select(Model).where(col(Model.id).in_(list(revisions)))):
        match = _match(model, revisions[stored_id(model)], terms)
        if match is not None:
            matches[stored_id(model)] = match
    return matches
