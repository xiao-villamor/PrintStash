"""The Library narrowed to what a free printer can start with what is loaded.

Default Library reads never come here. SQL leaves the Models that could match;
the exact check runs on them in the requested order until a page is full, and
stops after a bounded number so one request never walks the whole catalog.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import batched

from sqlalchemy import ColumnElement, Row, Select, SQLColumnExpression
from sqlmodel import Session, col

from app.core.errors import ErrorKind, OperationError
from app.db.models import CollectionRole, Model, PrinterRole, User
from app.db.transactions import read_snapshot
from app.modules.identity import printer_rbac, rbac
from app.modules.printing import print_candidates, print_readiness
from app.modules.printing.print_readiness import Match, ReadyPrinter
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    capabilities_for_provider,
)
from app.schemas.fleet import FleetSpoolLevels
from app.schemas.models import ModelListItem, ModelSort
from app.schemas.printable import (
    NothingPrintable,
    PrintableGroup,
    PrintableModel,
    PrintablePage,
    PrintableQuery,
)

from .browse import confirm_access, revision
from .filters import filtered_with_rank
from .listing import read_items_by_ids
from .pagination import (
    _apply_model_cursor,
    _decode_model_cursor,
    _encode_model_cursor,
    _narrowed_sort_value,
)

SCAN_LIMIT = 1000
CHECK_BATCH = 60


def page_items(
    session: Session,
    user: User,
    query: PrintableQuery,
    levels: FleetSpoolLevels,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> PrintablePage:
    with read_snapshot(session) as snapshot:
        authority = revision(session)
        page = _page(session, user, query, levels, capabilities)
        if not snapshot:
            confirm_access(session, authority.authorization_revision)
    if snapshot:
        confirm_access(session, authority.authorization_revision)
    return page


def _printers(
    session: Session,
    user: User,
    printer_id: int | None,
    levels: FleetSpoolLevels,
    capabilities: CapabilityLookup,
) -> tuple[list[ReadyPrinter], NothingPrintable]:
    if printer_id is None:
        ids = printer_rbac.accessible_printer_ids(session, user, PrinterRole.PRINT)
    else:
        printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.PRINT)
        ids = {printer_id}
    ready = print_readiness.ready_printers(
        session, ids, levels, capabilities=capabilities
    )
    return ready, (
        NothingPrintable.NO_FREE_PRINTER if ids else NothingPrintable.NO_PRINTER
    )


def _authorize(session: Session, user: User, query: PrintableQuery) -> None:
    authenticated_version = user.auth_version
    session.refresh(user)
    if not user.is_active or user.auth_version != authenticated_version:
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    if (
        query.printer_id is not None or query.printer_presence is not None
    ) and not user.is_superuser:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)


@dataclass
class _Search:
    """One caller's view of the Library, against the printers free right now."""

    session: Session
    user: User
    query: PrintableQuery
    printers: list[ReadyPrinter]

    @cached_property
    def spellings(self) -> print_candidates.Spellings:
        return print_candidates.read_spellings(self.session)

    @cached_property
    def models(self) -> tuple[Select, SQLColumnExpression | None]:
        """Starting a print needs the edit role on the Model's collection."""
        models, rank = filtered_with_rank(
            self.session,
            self.user,
            self.query.filters(),
            visible=rbac.accessible_collection_ids_stmt(
                self.session, self.user, CollectionRole.EDIT
            ),
        )
        if self.user.is_superuser:
            models = models.where(rbac.in_live_folder(col(Model.collection_id)))
        return models, rank

    @property
    def sort(self) -> ModelSort:
        if self.models[1] is None and self.query.sort is ModelSort.RELEVANCE:
            return ModelSort.DATE_DESC
        return self.query.sort

    @property
    def key(self) -> str:
        inputs = [
            self.user.id,
            self.query.model_dump(mode="json", exclude={"cursor", "limit"}),
        ]
        raw = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()[:16]

    def _certain(self) -> ColumnElement[bool]:
        return col(Model.active_design_version_id).in_(
            print_candidates.certain_versions(
                self.printers, self.spellings, self.query.ready_within_s
            )
        )

    def _possible(self, printers: list[ReadyPrinter]) -> ColumnElement[bool]:
        return col(Model.active_design_version_id).in_(
            print_candidates.possible_versions(
                printers, self.spellings, self.query.ready_within_s
            )
        )

    def candidates(self) -> Sequence[Row]:
        """Model, Design Version and sort value, in the order the page shows."""
        models, rank = self.models
        models = (
            models.where(self._certain())
            if self.query.group is PrintableGroup.READY
            else models.where(self._possible(self.printers), ~self._certain())
        )
        try:
            after = (
                _decode_model_cursor(self.query.cursor, self.sort, self.key)
                if self.query.cursor
                else None
            )
        except ValueError as exc:
            raise OperationError("browse_cursor_invalid") from exc
        value = _narrowed_sort_value(self.sort, rank)
        return self.session.execute(
            _apply_model_cursor(models, value, self.sort, after)
            .with_only_columns(
                col(Model.id), col(Model.active_design_version_id), value
            )
            .limit(SCAN_LIMIT)
        ).all()

    def matches(self, rows: Sequence[Row]) -> Iterator[Match | None]:
        """The exact answer for each candidate, read a few Models at a time."""
        for batch in batched(rows, CHECK_BATCH, strict=False):
            revisions = print_readiness.printable_revisions(
                self.session, [version_id for _, version_id, _ in batch]
            )
            for _, version_id, _ in batch:
                yield print_readiness.best_match(
                    revisions.get(version_id, ()),
                    self.printers,
                    self.query.ready_within_s,
                )

    def nothing(self) -> NothingPrintable:
        if self.query.group is PrintableGroup.CHECK:
            return NothingPrintable.NO_MATCH
        printers = print_candidates.any_material(self.printers)
        otherwise = self.session.execute(
            self.models[0]
            .with_only_columns(col(Model.id))
            .where(self._possible(printers))
            .limit(1)
        ).first()
        return (
            NothingPrintable.NO_MATCH
            if otherwise is None
            else NothingPrintable.NO_LOADED_FILAMENT
        )


def _page(
    session: Session,
    user: User,
    query: PrintableQuery,
    levels: FleetSpoolLevels,
    capabilities: CapabilityLookup,
) -> PrintablePage:
    _authorize(session, user, query)
    printers, without_printer = _printers(
        session, user, query.ready_printer_id, levels, capabilities
    )
    if not printers:
        return PrintablePage(
            items=[],
            next_cursor=None,
            nothing=without_printer,
            filament_amounts=levels.status,
        )
    search = _Search(session, user, query, printers)
    rows = search.candidates()
    found: list[tuple[int, Match]] = []
    checked = 0
    for (model_id, _, _), match in zip(rows, search.matches(rows), strict=False):
        checked += 1
        if match is not None:
            found.append((model_id, match))
        if len(found) == query.limit:
            break
    next_cursor = None
    if checked < len(rows) or len(rows) == SCAN_LIMIT:
        last_id, _, last_value = rows[checked - 1]
        next_cursor = _encode_model_cursor(
            search.sort, last_value, last_id, 0, search.key
        )
    items = {
        item.id: item
        for item in read_items_by_ids(
            session, user, [model_id for model_id, _ in found]
        )
    }
    return PrintablePage(
        items=[_item(items[model_id], match) for model_id, match in found],
        next_cursor=next_cursor,
        nothing=search.nothing() if not found and next_cursor is None else None,
        filament_amounts=levels.status,
    )


def _item(model: ModelListItem, match: Match) -> PrintableModel:
    return PrintableModel(
        model=model,
        printer_id=match.printer.id,
        printer_name=match.printer.name,
        file_id=match.revision.file_id,
        filename=match.revision.filename,
        revision_number=match.revision.number,
        revision_label=match.revision.label,
        choice=match.revision.choice,
        plate_index=match.toolpath.plate_index,
        estimated_time_s=match.toolpath.seconds,
        filament_g=match.toolpath.grams,
        sliced_for=match.toolpath.printer_model,
        reasons=list(match.reasons),
    )
