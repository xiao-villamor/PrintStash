"""The library name of a Model whose file is a marketplace print profile.

Owns how a publication's title and a profile's settings combine: a profile is titled
after its layers and walls, so on its own it does not say what the object is.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from printstash_core.imports.contracts import CaptureManifestV3, CaptureProfile
from sqlmodel import Session, col, select

from app.db.models import Collection, InboxItem, Model
from app.db.scopes import live
from app.db.text_bounds import fits

if TYPE_CHECKING:
    from app.modules.library.provenance import ProvenanceContext


def _one_line(value: str | None) -> str:
    return " ".join((value or "").split())


def _title(session: Session, context: ProvenanceContext) -> str:
    """The title the owner reviewed, or the one the page declared."""
    item = (
        session.get(InboxItem, context.inbox_item_id)
        if context.inbox_item_id is not None
        else None
    )
    if item is not None and (reviewed := _one_line(item.display_title)):
        return reviewed
    declared = context.manifest.source.fields.get("title")
    return _one_line(declared.value) if declared else ""


def _label(profile: CaptureProfile, captured: list[CaptureProfile]) -> str:
    """The profile's name, with its author and printer when another one shares it."""
    name = _one_line(profile.name)
    namesakes = [
        other
        for other in captured
        if _one_line(other.name).casefold() == name.casefold()
    ]
    facts = [fact for fact in (profile.author, profile.printer) if fact]
    return f"{name} ({', '.join(facts)})" if len(namesakes) > 1 and facts else name


def _combined(title: str, label: str) -> str:
    if title.casefold().startswith(label.casefold()):
        return title
    if title.casefold() in label.casefold():
        return label
    return f"{title} - {label}"


def _title_in_use(session: Session, title: str, home: Collection | None) -> bool:
    return (
        session.exec(
            select(Model.id)
            .where(
                Model.name == title,
                col(Model.collection_id) == (None if home is None else home.id),
                live(Model),
            )
            .limit(1)
        ).first()
        is not None
    )


def profile_model_name(
    session: Session,
    context: ProvenanceContext | None,
    collection: Callable[[], Collection | None] | None,
) -> str | None:
    """What to call this profile's Model, or None when the file's own name serves.

    A profile captured alone takes the title. Its settings are added when several came
    together, or when an earlier import already uses the title in the same Collection.
    """
    if (
        context is None
        or context.container_entry_path is not None
        or not isinstance(context.manifest, CaptureManifestV3)
    ):
        return None
    captured = context.manifest.profiles
    profile = captured.get(context.source_selection_id or "")
    title = _title(session, context)
    if profile is None or not title:
        return None
    name = title
    if len(captured) > 1 or _title_in_use(
        session, title, collection() if collection is not None else None
    ):
        name = _combined(title, _label(profile, list(captured.values())))
    return name if fits(Model.name, name) else None
