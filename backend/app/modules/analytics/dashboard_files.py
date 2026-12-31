"""A Statistics dashboard as a file another account or installation can open.

Panels name printers and collections by id, and an id means something else on
another installation. A file therefore carries each subject's name beside its
id, and an import states what every one of them becomes here. A name is a hint
for that choice, never a grant: a target must be one the importer can see.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import Session, col, select

from app.db.models import Collection, Printer, User
from app.modules.analytics.dashboards import (
    MAX_DASHBOARD_PANELS,
    DashboardCreate,
    DashboardName,
    DashboardPanel,
    DashboardRead,
    create_dashboard,
    list_dashboards,
    read_overview,
)
from app.modules.identity.printer_rbac import accessible_printer_ids
from app.modules.identity.rbac import accessible_collection_ids_stmt

FILE_FORMAT = "printstash.statistics-dashboard"

SubjectId = Annotated[int, Field(gt=0, le=2**63 - 1)]
MAX_SUBJECTS = MAX_DASHBOARD_PANELS


class DashboardSubject(BaseModel):
    """A printer or collection the panels name, as the exporter knew it."""

    model_config = ConfigDict(extra="forbid")

    id: SubjectId
    name: Annotated[str, Field(max_length=4096)] | None = None


class DashboardFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["printstash.statistics-dashboard"]
    version: Literal[1]
    name: DashboardName
    panels: list[DashboardPanel] = Field(max_length=MAX_DASHBOARD_PANELS)
    printers: list[DashboardSubject] = Field(
        default_factory=list, max_length=MAX_SUBJECTS
    )
    collections: list[DashboardSubject] = Field(
        default_factory=list, max_length=MAX_SUBJECTS
    )

    @model_validator(mode="after")
    def _distinct(self) -> DashboardFile:
        for ids, what in (
            ([panel.id for panel in self.panels], "Panel"),
            ([subject.id for subject in self.printers], "Printer"),
            ([subject.id for subject in self.collections], "Collection"),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError(f"{what} ids must be distinct")
        return self


class SubjectMatch(BaseModel):
    id: int
    name: str


class SubjectPreview(BaseModel):
    """A subject the file names, and the one here it most likely means."""

    id: int
    name: str | None
    match: SubjectMatch | None


class DashboardImportPreview(BaseModel):
    name: str
    panels: list[DashboardPanel]
    printers: list[SubjectPreview]
    collections: list[SubjectPreview]


class SubjectChoice(BaseModel):
    """What a subject of the file becomes; no target reads every one of its kind."""

    model_config = ConfigDict(extra="forbid")

    source: SubjectId
    target: SubjectId | None


class DashboardImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: DashboardFile
    name: DashboardName
    printers: list[SubjectChoice] = Field(default_factory=list, max_length=MAX_SUBJECTS)
    collections: list[SubjectChoice] = Field(
        default_factory=list, max_length=MAX_SUBJECTS
    )

    @model_validator(mode="after")
    def _one_choice_each(self) -> DashboardImport:
        for choices in (self.printers, self.collections):
            if len({choice.source for choice in choices}) != len(choices):
                raise ValueError("Choose once for each printer and collection")
        return self


class SubjectNotChosen(Exception):
    """A panel names a printer or collection the import did not decide about."""


class SubjectUnavailable(Exception):
    """An import points a panel at something the importer cannot see."""


def _used(panels: Iterable[DashboardPanel], field: str) -> list[int]:
    """The ids the panels name, in the order they first appear."""
    ids = (getattr(panel, field, None) for panel in panels)
    return list(dict.fromkeys(value for value in ids if value is not None))


def _visible_printers(session: Session, user: User) -> dict[int, str]:
    visible = accessible_printer_ids(session, user)
    rows = session.exec(select(Printer.id, Printer.name).order_by(col(Printer.id)))
    return {key: name for key, name in rows if key is not None and key in visible}


def _collections_by_id(
    session: Session, user: User, ids: Iterable[int]
) -> dict[int, str]:
    rows = session.exec(
        select(Collection.id, Collection.path).where(
            col(Collection.id).in_(list(ids)),
            col(Collection.id).in_(accessible_collection_ids_stmt(session, user)),
        )
    )
    return {key: path for key, path in rows if key is not None}


def _collections_by_path(
    session: Session, user: User, paths: Iterable[str]
) -> dict[int, str]:
    rows = session.exec(
        select(Collection.id, Collection.path).where(
            col(Collection.path).in_(list(paths)),
            col(Collection.id).in_(accessible_collection_ids_stmt(session, user)),
        )
    )
    return {key: path for key, path in rows if key is not None}


def _file(
    session: Session, user: User, name: str, panels: list[DashboardPanel]
) -> DashboardFile:
    printers = _used(panels, "printer_id")
    collections = _used(panels, "collection_id")
    printer_names = _visible_printers(session, user) if printers else {}
    paths = _collections_by_id(session, user, collections) if collections else {}
    return DashboardFile(
        format=FILE_FORMAT,
        version=1,
        name=name,
        panels=panels,
        printers=[
            DashboardSubject(id=key, name=printer_names.get(key)) for key in printers
        ],
        collections=[
            DashboardSubject(id=key, name=paths.get(key)) for key in collections
        ],
    )


def export_dashboard(
    session: Session, user: User, dashboard_id: int
) -> DashboardFile | None:
    assert user.id is not None
    for dashboard in list_dashboards(session, user.id):
        if dashboard.id == dashboard_id:
            return _file(session, user, dashboard.name, dashboard.panels)
    return None


def export_overview(session: Session, user: User) -> DashboardFile:
    """The user's overview as a dashboard file; importing it makes a dashboard."""
    assert user.id is not None
    return _file(session, user, "Overview", read_overview(session, user.id).panels)


def _previews(
    used: list[int], subjects: list[DashboardSubject], here: dict[int, str]
) -> list[SubjectPreview]:
    names = {subject.id: subject.name for subject in subjects}
    by_name: dict[str, list[int]] = {}
    for key, name in here.items():
        by_name.setdefault(name, []).append(key)
    previews: list[SubjectPreview] = []
    for source in used:
        name = names.get(source)
        named = by_name.get(name, []) if name is not None else []
        target = source if source in named else named[0] if len(named) == 1 else None
        previews.append(
            SubjectPreview(
                id=source,
                name=name,
                match=None
                if target is None
                else SubjectMatch(id=target, name=here[target]),
            )
        )
    return previews


def preview_import(
    session: Session, user: User, file: DashboardFile
) -> DashboardImportPreview:
    printers = _used(file.panels, "printer_id")
    collections = _used(file.panels, "collection_id")
    paths = [subject.name for subject in file.collections if subject.name is not None]
    return DashboardImportPreview(
        name=file.name,
        panels=file.panels,
        printers=_previews(
            printers,
            file.printers,
            _visible_printers(session, user) if printers else {},
        ),
        collections=_previews(
            collections,
            file.collections,
            _collections_by_path(session, user, paths) if collections else {},
        ),
    )


def _targets(
    used: list[int], choices: list[SubjectChoice], visible: Iterable[int]
) -> dict[int, int | None]:
    chosen = {choice.source: choice.target for choice in choices}
    if missing := [source for source in used if source not in chosen]:
        raise SubjectNotChosen(missing)
    targets = {source: chosen[source] for source in used}
    if {target for target in targets.values() if target is not None} - set(visible):
        raise SubjectUnavailable
    return targets


def import_dashboard(
    session: Session, user: User, payload: DashboardImport
) -> DashboardRead:
    """Make a new dashboard from a file, with every panel pointed at this library."""
    assert user.id is not None
    panels = payload.file.panels
    printers = _targets(
        _used(panels, "printer_id"),
        payload.printers,
        accessible_printer_ids(session, user),
    )
    wanted = [choice.target for choice in payload.collections if choice.target]
    collections = _targets(
        _used(panels, "collection_id"),
        payload.collections,
        _collections_by_id(session, user, wanted),
    )
    moved: list[dict[str, object]] = []
    for panel in panels:
        fields = panel.model_dump()
        for field, targets in (
            ("printer_id", printers),
            ("collection_id", collections),
        ):
            if fields.get(field) is not None:
                fields[field] = targets[fields[field]]
        moved.append(fields)
    return create_dashboard(
        session,
        user.id,
        DashboardCreate.model_validate({"name": payload.name, "panels": moved}),
    )
