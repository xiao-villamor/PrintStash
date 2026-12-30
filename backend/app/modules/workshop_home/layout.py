"""Each account's Home layout: which widgets it shows, where, and how large.

The layout is a placement on a twelve-column grid. A widget only describes
what to show; each one authorizes its own read when it is drawn. Saving
stores the arrangement, never data, so a layout cannot widen anyone's access.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from sqlalchemy import exists
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import HomeLayout, Printer, PrintJob, PrintJobState, User
from app.db.scopes import live
from app.db.setup_state import spoolman_enabled
from app.modules.printing.sent_files import is_print

COLUMNS = 12
MAX_ROWS = 96
MAX_WIDGET_ROWS = 24


class HomeWidget(StrEnum):
    RECENT_MODELS = "recent_models"
    CONTINUE = "continue"
    ATTENTION = "attention"
    LIBRARY_FIGURES = "library_figures"
    COLLECTIONS = "collections"
    HEAVIEST_MODELS = "heaviest_models"
    INBOX = "inbox"
    PRINTERS = "printers"
    STORAGE = "storage"
    PRINT_MONTH = "print_month"
    UTILIZATION = "utilization"
    MOST_PRINTED = "most_printed"
    PRINTER_ACTIVITY = "printer_activity"
    SPOOLS = "spools"
    CLOCK = "clock"
    SYSTEM_LOAD = "system_load"
    READY_TO_PRINT = "ready_to_print"


# The server answers these reads for administrators only.
ADMIN_WIDGETS = frozenset(
    {
        HomeWidget.STORAGE,
        HomeWidget.PRINT_MONTH,
        HomeWidget.UTILIZATION,
        HomeWidget.MOST_PRINTED,
        HomeWidget.PRINTER_ACTIVITY,
        HomeWidget.SPOOLS,
        HomeWidget.SYSTEM_LOAD,
    }
)


@dataclass(frozen=True)
class _Size:
    w: int
    h: int


# The smallest cell in which each widget still reads; the client offers no smaller.
MIN_SIZE: dict[HomeWidget, _Size] = {
    HomeWidget.RECENT_MODELS: _Size(4, 4),
    HomeWidget.CONTINUE: _Size(3, 1),
    HomeWidget.ATTENTION: _Size(3, 2),
    HomeWidget.LIBRARY_FIGURES: _Size(3, 2),
    HomeWidget.COLLECTIONS: _Size(3, 3),
    HomeWidget.HEAVIEST_MODELS: _Size(3, 3),
    HomeWidget.INBOX: _Size(3, 2),
    HomeWidget.PRINTERS: _Size(6, 3),
    HomeWidget.STORAGE: _Size(3, 3),
    HomeWidget.PRINT_MONTH: _Size(6, 2),
    HomeWidget.UTILIZATION: _Size(6, 3),
    HomeWidget.MOST_PRINTED: _Size(3, 3),
    HomeWidget.PRINTER_ACTIVITY: _Size(3, 3),
    HomeWidget.SPOOLS: _Size(3, 3),
    HomeWidget.CLOCK: _Size(2, 2),
    HomeWidget.SYSTEM_LOAD: _Size(3, 3),
    HomeWidget.READY_TO_PRINT: _Size(3, 3),
}


class Placement(BaseModel):
    """One widget's cell: column and row of its top-left corner, then its span."""

    model_config = ConfigDict(extra="forbid")

    widget: HomeWidget
    x: int = Field(ge=0, lt=COLUMNS)
    y: int = Field(ge=0, lt=MAX_ROWS)
    w: int = Field(ge=1, le=COLUMNS)
    h: int = Field(ge=1, le=MAX_WIDGET_ROWS)

    @model_validator(mode="after")
    def _fits(self) -> Placement:
        if self.x + self.w > COLUMNS:
            raise ValueError(f"{self.widget} extends past column {COLUMNS}")
        least = MIN_SIZE[self.widget]
        if self.w < least.w or self.h < least.h:
            raise ValueError(
                f"{self.widget} needs at least {least.w} columns and {least.h} rows"
            )
        return self


def _overlaps(a: Placement, b: Placement) -> bool:
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


class HomeLayoutUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    widgets: list[Placement] = Field(max_length=len(HomeWidget))

    @model_validator(mode="after")
    def _distinct_cells(self) -> HomeLayoutUpdate:
        seen: set[HomeWidget] = set()
        for index, placement in enumerate(self.widgets):
            if placement.widget in seen:
                raise ValueError(f"{placement.widget} appears twice")
            seen.add(placement.widget)
            for other in self.widgets[:index]:
                if _overlaps(placement, other):
                    raise ValueError(f"{placement.widget} overlaps {other.widget}")
        return self


class HomeLayoutFile(HomeLayoutUpdate):
    """A Home arrangement another account or installation can open."""

    format: Literal["printstash.home-layout"]
    version: Literal[1]


class HomeLayoutPreview(BaseModel):
    """What a file would place for this account, before anything is saved."""

    widgets: list[Placement]
    unavailable: list[HomeWidget]


class HomeLayoutRead(BaseModel):
    widgets: list[Placement]
    # False while the account still sees the default arrangement.
    customized: bool


_PLACEMENTS = TypeAdapter(list[Placement])


class WidgetNotAvailable(ValueError):
    """The account may not place a widget whose read it cannot make."""

    def __init__(self, widget: HomeWidget):
        super().__init__(f"{widget} is for administrators")
        self.widget = widget


def available(user: User, widget: HomeWidget) -> bool:
    return user.is_superuser or widget not in ADMIN_WIDGETS


def _place(rows: list[tuple[HomeWidget, int, int, int]]) -> list[Placement]:
    """Stack rows of (widget, column, width, height) from the top, left to right."""
    placements: list[Placement] = []
    bottom = [0] * COLUMNS
    for widget, x, w, h in rows:
        y = max(bottom[x : x + w])
        placements.append(Placement(widget=widget, x=x, y=y, w=w, h=h))
        bottom[x : x + w] = [y + h] * w
    return placements


def default_layout(session: Session, user: User) -> list[Placement]:
    """A Home that leaves out what the workshop does not have yet.

    A workshop without printers or finished prints would otherwise open on
    widgets that only say so; they join the default once there is something
    to show. The printers and what needs attention come first, so nobody
    scrolls to learn that a print stopped. A saved layout keeps whatever its
    owner placed.
    """
    admin = user.is_superuser
    has_printers = session.exec(select(exists().where(live(Printer)))).one()
    # The month's widgets would only say "nothing printed" without a recent print
    # that Statistics counts.
    since = utcnow() - timedelta(days=30)
    has_prints = (
        admin
        and session.exec(
            select(
                exists().where(
                    col(PrintJob.state) == PrintJobState.COMPLETED,
                    col(PrintJob.finished_at) >= since,
                    is_print(),
                    # Statistics leaves out the prints of a removed printer.
                    col(PrintJob.printer_id) == col(Printer.id),
                    live(Printer),
                )
            )
        ).one()
    )
    spoolman = admin and spoolman_enabled(session)

    rows: list[tuple[HomeWidget, int, int, int]] = []
    if has_printers:
        rows += [(HomeWidget.PRINTERS, 0, 8, 4), (HomeWidget.ATTENTION, 8, 4, 4)]
    if has_prints:
        rows.append((HomeWidget.PRINT_MONTH, 0, 12, 2))
    rows += [
        (HomeWidget.LIBRARY_FIGURES, 0, 4, 3),
        (HomeWidget.STORAGE if admin else HomeWidget.HEAVIEST_MODELS, 4, 4, 3),
        (HomeWidget.COLLECTIONS, 8, 4, 3),
    ]
    if has_printers and admin:
        rows += [
            (HomeWidget.UTILIZATION, 0, 8, 4),
            (HomeWidget.PRINTER_ACTIVITY, 8, 4, 4),
        ]
    side: list[HomeWidget] = []
    if has_prints:
        side.append(HomeWidget.MOST_PRINTED)
    side.append(HomeWidget.HEAVIEST_MODELS if admin else HomeWidget.INBOX)
    if spoolman:
        side.append(HomeWidget.SPOOLS)
    # The column beside the models ends where they do: the last collection,
    # then two widgets sharing six rows or one taking them all. Whatever does
    # not fit shares one row underneath, so neither column runs on alone.
    beside, under = side[:2], side[2:]
    rows += [
        (HomeWidget.RECENT_MODELS, 0, 8, 7),
        (HomeWidget.CONTINUE, 8, 4, 1),
        *((widget, 8, 4, 6 // len(beside)) for widget in beside),
    ]
    width = COLUMNS // max(1, len(under))
    rows += [(widget, index * width, width, 3) for index, widget in enumerate(under)]
    return _place(rows)


def read_layout(session: Session, user: User) -> HomeLayoutRead:
    """The account's saved layout, or the default one when it has not changed it.

    A widget the account can no longer read, after losing administrator
    rights, drops out of the answer and leaves its cell empty.
    """
    assert user.id is not None
    row = session.get(HomeLayout, user.id)
    if row is None:
        return HomeLayoutRead(widgets=default_layout(session, user), customized=False)
    saved = _PLACEMENTS.validate_python(json.loads(row.widgets_json))
    return HomeLayoutRead(
        widgets=[p for p in saved if available(user, p.widget)], customized=True
    )


def save_layout(
    session: Session, user: User, payload: HomeLayoutUpdate
) -> HomeLayoutRead:
    assert user.id is not None
    for placement in payload.widgets:
        if not available(user, placement.widget):
            raise WidgetNotAvailable(placement.widget)
    row = session.get(HomeLayout, user.id) or HomeLayout(
        user_id=user.id, widgets_json="[]"
    )
    row.widgets_json = _PLACEMENTS.dump_json(payload.widgets).decode()
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return read_layout(session, user)


def export_layout(session: Session, user: User) -> HomeLayoutFile:
    return HomeLayoutFile(
        format="printstash.home-layout",
        version=1,
        widgets=read_layout(session, user).widgets,
    )


def preview_layout(user: User, file: HomeLayoutFile) -> HomeLayoutPreview:
    return HomeLayoutPreview(
        widgets=[p for p in file.widgets if available(user, p.widget)],
        unavailable=[p.widget for p in file.widgets if not available(user, p.widget)],
    )


def reset_layout(session: Session, user: User) -> HomeLayoutRead:
    """Forget the account's arrangement; Home is the default again."""
    assert user.id is not None
    row = session.get(HomeLayout, user.id)
    if row is not None:
        session.delete(row)
        session.commit()
    return read_layout(session, user)
