"""Batched library and print statistics with bounded caches."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from typing import Literal, Optional

from sqlalchemy import Select, and_, case, func
from sqlalchemy import select as sa_select
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session as SASession
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import Select as ModelSelect

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    Collection,
    File,
    FileType,
    Metadata,
    Model,
    Printer,
    PrintFailure,
    PrintJob,
    PrintJobState,
    Tag,
    User,
)
from app.db.scopes import live
from app.modules.analytics.print_facts import (
    DashboardPrint,
    confirmed_terminal_print,
    left_out_prints,
    live_terminal_prints,
    print_outcome,
    projected_failure_category,
)
from app.modules.analytics.reads import projected_dashboard_prints
from app.modules.printing import print_photos, print_reviews
from app.schemas.models import (
    LeftOutPrintsRead,
    LibraryCountsRead,
    PrintOutcomesRead,
    PrintStatisticsRead,
    StorageUsageRead,
    VaultStatsRead,
)
from app.schemas.print_history_statistics import (
    FinishedPrintState,
    LeftOutPrintReason,
    PrintedRevision,
    PrintedRevisionTotals,
    PrinterPrintHistoryRead,
    PrintHistoryJobRead,
    PrintHistoryJobsRead,
    PrintHistoryTotals,
)

from . import print_panels
from .access import accessible_live_model_ids_stmt

# ---------------------------------------------------------------------------
# Vault stats
# ---------------------------------------------------------------------------


# ``backend.usage()`` walks the whole storage tree (or lists the bucket). The
# dashboard calls it on every load, where a slightly stale total is fine.
_USAGE_TTL_S = 60.0

_usage_cache: dict[tuple[str, str], tuple[float, dict]] = {}


def _cached_storage_usage(session: Session) -> dict:
    """Storage usage, recomputed at most once per minute per configured backend.

    Keyed on the effective backend + data dir so a runtime reconfiguration (and
    each test's tmp_path) gets its own entry. Failures are not cached: a
    transient S3 error should not pin an error state for a minute.
    """
    key = (str(settings.storage_backend), str(settings.data_dir))
    now = monotonic()
    hit = _usage_cache.get(key)
    if hit is not None and now - hit[0] < _USAGE_TTL_S:
        return hit[1]
    from app.modules.storage.storage_inventory import legacy_usage

    usage = legacy_usage(session)
    _usage_cache[key] = (now, usage)
    return usage


def library_counts(session: Session, user: User) -> LibraryCountsRead:
    """The Model and file totals of ``vault_stats``, without vault-wide facts.

    A read-only dashboard key reads this instead of ``vault_stats``, whose
    collection, tag, printer and storage figures ignore the caller's access.
    """
    model_ids = accessible_live_model_ids_stmt(session, user).cte("vault_models")
    model_count, file_count = session.exec(
        select(
            select(func.count()).select_from(model_ids).scalar_subquery(),
            select(func.count(col(File.id)))
            .join(model_ids, model_ids.c.id == File.model_id)
            .where(live(File))
            .scalar_subquery(),
        )
    ).one()
    return LibraryCountsRead(model_count=model_count, file_count=file_count)


def vault_stats(session: Session, user: User) -> VaultStatsRead:
    live_model_ids = accessible_live_model_ids_stmt(session, user).cte("vault_models")
    file_stats = (
        select(
            func.count(col(File.id)).label("file_count"),
            func.coalesce(func.sum(File.size_bytes), 0).label("indexed_size"),
            func.coalesce(
                func.sum(case((col(File.file_type) != FileType.GCODE, 1), else_=0)), 0
            ).label("source_file_count"),
            func.coalesce(
                func.sum(case((col(File.file_type) == FileType.GCODE, 1), else_=0)), 0
            ).label("gcode_file_count"),
        )
        .join(live_model_ids, live_model_ids.c.id == File.model_id)
        .where(live(File))
        .cte("vault_file_stats")
    )
    counts = session.exec(
        ModelSelect[int, int, int, int, int, int, int, int](
            select(func.count()).select_from(live_model_ids).scalar_subquery(),
            file_stats.c.file_count,
            file_stats.c.indexed_size,
            file_stats.c.source_file_count,
            file_stats.c.gcode_file_count,
            select(func.count(col(Collection.id)))
            .where(live(Collection))
            .scalar_subquery(),
            select(func.count(col(Tag.id))).where(live(Tag)).scalar_subquery(),
            select(func.count(col(Printer.id))).where(live(Printer)).scalar_subquery(),
        ).select_from(file_stats)
    ).one()
    (
        model_count,
        file_count,
        indexed_size,
        source_file_count,
        gcode_file_count,
        collection_count,
        tag_count,
        printer_count,
    ) = counts

    try:
        storage_usage = StorageUsageRead(**_cached_storage_usage(session))
    except Exception as exc:
        storage_usage = StorageUsageRead(
            backend=settings.storage_backend,
            ok=False,
            error=exc.__class__.__name__,
        )

    return VaultStatsRead(
        model_count=int(model_count or 0),
        file_count=int(file_count or 0),
        source_file_count=int(source_file_count or 0),
        gcode_file_count=int(gcode_file_count or 0),
        collection_count=int(collection_count or 0),
        tag_count=int(tag_count or 0),
        printer_count=int(printer_count or 0),
        indexed_size_bytes=int(indexed_size or 0),
        storage=storage_usage,
    )


# Supported preset windows → lookback in days; None means "all time".
_STATS_PERIODS: dict[str, Optional[int]] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "1y": 365,
    "all": None,
}

_DAILY_SPAN = timedelta(days=90, hours=1)


@dataclass(frozen=True)
class StatsWindow:
    """Prints that finished in ``[start_at, end_at)``; no start reaches all history.

    ``period`` names the preset that produced the window, or ``custom`` for
    explicit bounds, so a read reports which window it answered.
    """

    period: str
    start_at: datetime | None
    end_at: datetime


def stats_window(
    period: str,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> StatsWindow:
    """Resolve a preset, or explicit bounds when a start is given.

    Explicit bounds win over the preset and must be ordered. Without a start the
    preset counts back from ``end_at`` (now by default).
    """
    end = ensure_utc(end_at) if end_at is not None else utcnow()
    if start_at is not None:
        start = ensure_utc(start_at)
        if start >= end:
            raise OperationError("stats_window_empty", kind=ErrorKind.UNPROCESSABLE)
        return StatsWindow("custom", start, end)
    if period not in _STATS_PERIODS:
        period = "30d"
    lookback = _STATS_PERIODS[period]
    return StatsWindow(
        period, end - timedelta(days=lookback) if lookback is not None else None, end
    )


def print_statistics(session: Session, window: StatsWindow) -> PrintStatisticsRead:
    """Aggregate print outcomes and completed-job costs over a time window.

    Reads the cost and effective filament grams that were resolved and
    frozen once, at completion time (see
    ``print_results.resolve_completion_cost``), rather than re-hydrating
    every job row and re-matching a filament profile on every dashboard
    load. A profile's price edited after a print completed does not change
    that print's historical cost.
    """
    start_at, end_at = window.start_at, window.end_at
    terminal = projected_dashboard_prints(session, start_at, end_at)
    if terminal is None:
        terminal = _transactional_print_rows(session, start_at, end_at)
    outcomes = Counter(item.state for item in terminal)
    completed = [item for item in terminal if item.state is PrintJobState.COMPLETED]
    totals = print_panels.tally_prints(completed)
    return PrintStatisticsRead(
        period=window.period,
        start_at=start_at,
        end_at=end_at,
        total_prints=totals.print_count,
        total_cost=totals.cost,
        total_filament_g=totals.filament_g,
        avg_filament_g=totals.avg_filament_g,
        total_print_time_s=totals.print_time_s,
        top_collections=print_panels.top_collections(completed),
        top_filaments=print_panels.top_filaments(completed),
        top_models=print_panels.top_models(completed),
        top_printers=print_panels.top_printers(completed),
        cost_over_time=print_panels.cost_over_time(
            completed,
            monthly=start_at is None or end_at - start_at > _DAILY_SPAN,
        ),
        outcomes=PrintOutcomesRead(
            failed=outcomes[PrintJobState.FAILED],
            cancelled=outcomes[PrintJobState.CANCELLED],
        ),
        left_out=_left_out(session, start_at, end_at),
        prints_without_model=sum(item.model_name is None for item in completed),
        printer_failures=print_panels.printer_failures(terminal),
        printer_filaments=print_panels.printer_filaments(completed),
        data_coverage=print_panels.data_coverage(completed),
    )


def _in_window[S: Select](
    query: S, anchor, start_at: datetime | None, end_at: datetime
) -> S:
    if start_at is not None:
        query = query.where(anchor >= ensure_utc(start_at).replace(tzinfo=None))
    return query.where(anchor < ensure_utc(end_at).replace(tzinfo=None))


def _left_out(
    session: SASession, start_at: datetime | None, end_at: datetime
) -> list[LeftOutPrintsRead]:
    skipped = left_out_prints()
    rows = _in_window(
        skipped, skipped.selected_columns.occurred_at, start_at, end_at
    ).subquery()
    counts = {
        (LeftOutPrintReason(reason), state): count
        for reason, state, count in session.execute(
            sa_select(rows.c.reason, rows.c.state, func.count()).group_by(
                rows.c.reason, rows.c.state
            )
        )
    }
    return [
        LeftOutPrintsRead(
            reason=reason,
            completed=counts.get((reason, PrintJobState.COMPLETED), 0),
            failed=counts.get((reason, PrintJobState.FAILED), 0),
            cancelled=counts.get((reason, PrintJobState.CANCELLED), 0),
        )
        for reason in LeftOutPrintReason
        if any(key[0] is reason for key in counts)
    ]


def _transactional_print_rows(
    session: SASession, start_at: datetime | None, end_at: datetime
) -> list[DashboardPrint]:
    scope = live_terminal_prints()
    anchor = scope.selected_columns.occurred_at
    query = scope.with_only_columns(
        print_outcome(),
        col(PrintJob.cost),
        col(PrintJob.filament_g_effective),
        col(PrintJob.filament_used_g),
        col(PrintJob.actual_duration_s),
        anchor,
        col(Model.collection_id),
        col(Model.id),
        case((col(Model.hash) != SENTINEL_MODEL_HASH, col(Model.name))),
        col(Collection.name),
        col(Collection.path),
        col(PrintJob.printer_id),
        col(Printer.name),
        func.coalesce(col(Printer.name), col(PrintJob.printer_name)),
        func.nullif(col(Metadata.material_type), ""),
        col(Metadata.material_brand),
        col(Metadata.estimated_time_s),
        col(PrintJob.started_at),
        col(PrintJob.finished_at),
        col(PrintJob.start_time_known) & col(PrintJob.finish_time_known),
    ).outerjoin(Metadata, col(Metadata.file_id) == col(PrintJob.file_id))
    query = _in_window(query, anchor, start_at, end_at)
    return [
        DashboardPrint(*row)
        for row in session.execute(query.order_by(col(PrintJob.id)))
    ]


def _printer_history_rows(printer_id: int, window: StatsWindow):
    anchor = func.coalesce(col(PrintJob.finished_at), col(PrintJob.created_at))
    known_revision = and_(
        col(File.file_type) == FileType.GCODE,
        col(File.sha256) != SENTINEL_FILE_HASH,
        col(Model.hash) != SENTINEL_MODEL_HASH,
    )
    end_at = window.end_at.replace(tzinfo=None)
    query = (
        sa_select(
            col(PrintJob.id),
            func.coalesce(
                col(PrintJob.external_display_name), col(PrintJob.remote_filename)
            ).label("filename"),
            print_outcome().label("state"),
            col(PrintJob.state).label("printer_state"),
            col(PrintJob.started_at),
            projected_failure_category(),
            col(PrintJob.error),
            anchor.label("occurred_at"),
            case(
                (print_outcome() == PrintJobState.COMPLETED, col(PrintJob.cost))
            ).label("cost"),
            case((known_revision, col(File.id))).label("file_id"),
            case((known_revision, col(Model.name))).label("model_name"),
            case((known_revision, col(File.original_filename))).label(
                "revision_filename"
            ),
            case((known_revision, col(File.version))).label("version"),
            case((known_revision, col(File.revision_label))).label("revision_label"),
        )
        .select_from(PrintJob)
        .join(Printer, col(Printer.id) == col(PrintJob.printer_id))
        .outerjoin(PrintFailure, col(PrintFailure.job_id) == col(PrintJob.id))
        .join(File, col(File.id) == col(PrintJob.file_id))
        .join(
            Model,
            and_(
                col(Model.id) == col(PrintJob.model_id),
                col(Model.id) == col(File.model_id),
            ),
        )
        .outerjoin(Collection, col(Collection.id) == col(Model.collection_id))
        .where(
            col(PrintJob.printer_id) == printer_id,
            confirmed_terminal_print(),
            live(PrintJob),
            live(Printer),
            live(File),
            live(Model),
            live(Collection),
            anchor < end_at,
        )
    )
    if window.start_at is not None:
        query = query.where(anchor >= window.start_at.replace(tzinfo=None))
    return query.subquery()


def _history_totals(rows):
    return (
        func.count(case((rows.c.state == PrintJobState.COMPLETED, 1))).label(
            "completed"
        ),
        func.count(case((rows.c.state == PrintJobState.FAILED, 1))).label("failed"),
        func.count(case((rows.c.state == PrintJobState.CANCELLED, 1))).label(
            "cancelled"
        ),
        func.count(rows.c.cost).label("known_cost"),
        func.sum(rows.c.cost).label("total_cost"),
    )


def _printed_revision(row: RowMapping) -> PrintedRevision | None:
    if row["file_id"] is None:
        return None
    return PrintedRevision(
        file_id=row["file_id"],
        model_name=row["model_name"],
        filename=row["revision_filename"],
        version=row["version"],
        label=row["revision_label"],
    )


def _history_mappings[*Ts](session: SASession, statement: Select[*Ts]):
    return session.execute(statement).mappings()


def printer_print_history(
    session: Session,
    printer_id: int,
    window: StatsWindow,
    limit: int,
    offset: int,
) -> PrinterPrintHistoryRead:
    rows = _printer_history_rows(printer_id, window)
    totals = _history_totals(rows)
    total = _history_mappings(session, sa_select(*totals).select_from(rows)).one()
    revision = (
        rows.c.file_id,
        rows.c.model_name,
        rows.c.revision_filename,
        rows.c.version,
        rows.c.revision_label,
    )
    page = _history_mappings(
        session,
        sa_select(*revision, *totals)
        .group_by(*revision)
        .order_by(
            func.max(rows.c.occurred_at).desc(), rows.c.file_id.asc().nulls_last()
        )
        .offset(offset)
        .limit(limit + 1),
    ).all()
    return PrinterPrintHistoryRead(
        end_at=window.end_at,
        totals=PrintHistoryTotals.model_validate(total),
        revisions=[
            PrintedRevisionTotals.model_validate(
                dict(row, revision=_printed_revision(row))
            )
            for row in page[:limit]
        ],
        has_more=len(page) > limit,
    )


def printer_print_history_jobs(
    session: Session,
    printer_id: int,
    window: StatsWindow,
    limit: int,
    offset: int,
    state: FinishedPrintState | None,
    revision: int | Literal["unknown"] | None,
) -> PrintHistoryJobsRead:
    rows = _printer_history_rows(printer_id, window)
    query = sa_select(rows)
    if state is not None:
        query = query.where(rows.c.state == PrintJobState(state))
    if revision == "unknown":
        query = query.where(rows.c.file_id.is_(None))
    elif revision is not None:
        query = query.where(rows.c.file_id == revision)
    page = _history_mappings(
        session,
        query.order_by(rows.c.occurred_at.desc(), rows.c.id.desc())
        .offset(offset)
        .limit(limit + 1),
    ).all()
    photos = print_photos.finish_photo_ids(session, {row["id"] for row in page[:limit]})
    reviews = print_reviews.for_jobs(
        session,
        {
            row["id"]: print_reviews.Run(row["printer_state"], row["started_at"])
            for row in page[:limit]
        },
    )
    return PrintHistoryJobsRead(
        items=[
            PrintHistoryJobRead.model_validate(
                dict(
                    row,
                    state=row["printer_state"],
                    finish_photo_id=photos.get(row["id"]),
                    **reviews[row["id"]],
                    revision=_printed_revision(row),
                    occurred_at=ensure_utc(row["occurred_at"]),
                )
            )
            for row in page[:limit]
        ],
        has_more=len(page) > limit,
    )
