"""Batched library and print statistics with bounded caches."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from typing import Literal, Optional

from sqlalchemy import and_, case, func
from sqlalchemy.engine import RowMapping
from sqlmodel import Session, col, select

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
    live_terminal_prints,
    projected_failure_category,
)
from app.modules.analytics.reads import projected_dashboard_prints
from app.schemas.models import (
    CollectionStatRead,
    FilamentStatRead,
    LibraryCountsRead,
    ModelStatRead,
    PrintDataCoverageRead,
    PrinterFailuresRead,
    PrinterFilamentStatRead,
    PrinterStatRead,
    PrintOutcomesRead,
    PrintStatisticsRead,
    StorageUsageRead,
    TimeBucketRead,
    VaultStatsRead,
)
from app.schemas.print_history_statistics import (
    FinishedPrintState,
    PrintedRevision,
    PrintedRevisionTotals,
    PrinterPrintHistoryRead,
    PrintHistoryJobRead,
    PrintHistoryJobsRead,
    PrintHistoryTotals,
)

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
    model_count, file_count = session.execute(
        select(
            select(func.count()).select_from(model_ids).scalar_subquery(),
            select(func.count(File.id))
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
            func.count(File.id).label("file_count"),
            func.coalesce(func.sum(File.size_bytes), 0).label("indexed_size"),
            func.coalesce(
                func.sum(case((File.file_type != FileType.GCODE, 1), else_=0)), 0
            ).label("source_file_count"),
            func.coalesce(
                func.sum(case((File.file_type == FileType.GCODE, 1), else_=0)), 0
            ).label("gcode_file_count"),
        )
        .join(live_model_ids, live_model_ids.c.id == File.model_id)
        .where(live(File))
        .cte("vault_file_stats")
    )
    counts = session.execute(
        select(
            select(func.count()).select_from(live_model_ids).scalar_subquery(),
            file_stats.c.file_count,
            file_stats.c.indexed_size,
            file_stats.c.source_file_count,
            file_stats.c.gcode_file_count,
            select(func.count(Collection.id)).where(live(Collection)).scalar_subquery(),
            select(func.count(Tag.id)).where(live(Tag)).scalar_subquery(),
            select(func.count(Printer.id)).where(live(Printer)).scalar_subquery(),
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
    rows = projected_dashboard_prints(session, start_at, end_at)
    if rows is None:
        rows = _transactional_print_rows(session, start_at, end_at)

    terminal_counts: Counter[PrintJobState] = Counter()
    printer_outcomes: defaultdict[
        tuple[int | None, str | None], Counter[PrintJobState]
    ] = defaultdict(Counter)
    recorded_time = slicer_time = recorded_filament = slicer_filament = known_cost = 0

    total_cost = 0.0
    has_cost = False
    total_filament_g = 0.0
    has_filament = False
    total_duration_s = 0
    grams_samples = 0
    grams_sum = 0.0

    bucket_monthly = start_at is None or end_at - start_at > timedelta(days=90)

    collection_acc: dict[Optional[int], dict] = {}
    filament_acc: dict[tuple, dict] = {}
    printer_filament_acc: dict[tuple, dict] = {}
    model_acc: dict[int, dict] = {}
    printer_acc: dict[Optional[int], dict] = {}
    time_acc: dict[str, dict] = {}

    for (
        state,
        cost,
        grams,
        measured_grams,
        duration,
        occurred_at,
        cid,
        model_id,
        model_name,
        cname,
        cpath,
        printer_id,
        registered_printer_name,
        printer_name,
        mtype,
        mbrand,
        estimated_time_s,
    ) in rows:
        terminal_counts[state] += 1
        printer_outcomes[printer_id, printer_name][state] += 1
        if state is not PrintJobState.COMPLETED:
            continue
        if duration is not None:
            recorded_time += 1
        elif estimated_time_s is not None:
            slicer_time += 1
            duration = estimated_time_s
        if measured_grams is not None:
            recorded_filament += 1
        elif grams is not None:
            slicer_filament += 1
        if cost is not None:
            known_cost += 1
            total_cost += cost
            has_cost = True
        if grams is not None:
            total_filament_g += grams
            has_filament = True
            grams_sum += grams
            grams_samples += 1
        if duration is not None:
            total_duration_s += duration

        # Top collections (Uncategorized bucket when the model has no collection).
        c = collection_acc.setdefault(
            cid,
            {
                "name": cname if cid is not None else "Uncategorized",
                "path": cpath if cid is not None else None,
                "print_count": 0,
                "total_cost": 0.0,
                "has_cost": False,
            },
        )
        c["print_count"] += 1
        if cost is not None:
            c["total_cost"] += cost
            c["has_cost"] = True

        if model_name is not None:
            model_stat = model_acc.setdefault(
                model_id,
                {"name": model_name, "print_count": 0, "total_g": 0.0, "has_g": False},
            )
            model_stat["print_count"] += 1
            if grams is not None:
                model_stat["total_g"] += grams
                model_stat["has_g"] = True

        printer_stat = printer_acc.setdefault(
            printer_id,
            {
                "name": registered_printer_name or "Unassigned / manual",
                "print_count": 0,
                "print_time_s": 0,
            },
        )
        printer_stat["print_count"] += 1
        if duration is not None:
            printer_stat["print_time_s"] += duration

        # Top filaments grouped by (material_type, material_brand).
        f = filament_acc.setdefault(
            (mtype, mbrand),
            {
                "material_type": mtype,
                "material_brand": mbrand,
                "print_count": 0,
                "total_g": 0.0,
                "has_g": False,
                "total_cost": 0.0,
                "has_cost": False,
            },
        )
        f["print_count"] += 1
        if grams is not None:
            f["total_g"] += grams
            f["has_g"] = True
        if cost is not None:
            f["total_cost"] += cost
            f["has_cost"] = True

        if grams is not None:
            usage = printer_filament_acc.setdefault(
                (printer_id, printer_name, mtype, mbrand),
                {
                    "total_g": 0.0,
                    "print_count": 0,
                },
            )
            usage["total_g"] += grams
            usage["print_count"] += 1

        # Cost-over-time buckets keyed by day (≤90d) or month (longer/all).
        when = ensure_utc(occurred_at)
        key = when.strftime("%Y-%m") if bucket_monthly else when.strftime("%Y-%m-%d")
        b = time_acc.setdefault(
            key,
            {
                "cost": 0.0,
                "has_cost": False,
                "filament_g": 0.0,
                "has_g": False,
                "print_count": 0,
            },
        )
        b["print_count"] += 1
        if cost is not None:
            b["cost"] += cost
            b["has_cost"] = True
        if grams is not None:
            b["filament_g"] += grams
            b["has_g"] = True

    top_collections = [
        CollectionStatRead(
            collection_id=cid,
            name=v["name"],
            path=v["path"],
            print_count=v["print_count"],
            total_cost=round(v["total_cost"], 4) if v["has_cost"] else None,
        )
        for cid, v in sorted(
            collection_acc.items(), key=lambda kv: kv[1]["print_count"], reverse=True
        )
    ][:10]

    top_filaments = [
        FilamentStatRead(
            material_type=v["material_type"],
            material_brand=v["material_brand"],
            print_count=v["print_count"],
            total_g=round(v["total_g"], 2) if v["has_g"] else None,
            total_cost=round(v["total_cost"], 4) if v["has_cost"] else None,
        )
        for v in sorted(
            filament_acc.values(), key=lambda x: x["print_count"], reverse=True
        )
    ][:10]

    top_models = [
        ModelStatRead(
            model_id=model_id,
            name=v["name"],
            print_count=v["print_count"],
            total_g=round(v["total_g"], 2) if v["has_g"] else None,
        )
        for model_id, v in sorted(
            model_acc.items(), key=lambda kv: kv[1]["print_count"], reverse=True
        )
    ][:10]

    top_printers = [
        PrinterStatRead(
            printer_id=printer_id,
            name=v["name"],
            print_count=v["print_count"],
            print_time_s=v["print_time_s"],
        )
        for printer_id, v in sorted(
            printer_acc.items(), key=lambda kv: kv[1]["print_time_s"], reverse=True
        )
    ][:10]

    cost_over_time = [
        TimeBucketRead(
            bucket=key,
            cost=round(v["cost"], 4) if v["has_cost"] else None,
            filament_g=round(v["filament_g"], 2) if v["has_g"] else None,
            print_count=v["print_count"],
        )
        for key, v in sorted(time_acc.items())
    ]

    printer_failures = sorted(
        (
            PrinterFailuresRead(
                printer_id=printer_id,
                name=name,
                failed=counts[PrintJobState.FAILED],
                completed=counts[PrintJobState.COMPLETED],
            )
            for (printer_id, name), counts in printer_outcomes.items()
            if counts[PrintJobState.FAILED]
        ),
        key=lambda item: (
            -item.failed,
            item.printer_id if item.printer_id is not None else 0,
            item.name is None,
            item.name,
        ),
    )[:10]

    return PrintStatisticsRead(
        period=window.period,
        start_at=start_at,
        end_at=end_at,
        total_prints=terminal_counts[PrintJobState.COMPLETED],
        total_cost=round(total_cost, 4) if has_cost else None,
        total_filament_g=round(total_filament_g, 2) if has_filament else None,
        avg_filament_g=(round(grams_sum / grams_samples, 2) if grams_samples else None),
        total_print_time_s=total_duration_s,
        top_collections=top_collections,
        top_filaments=top_filaments,
        top_models=top_models,
        top_printers=top_printers,
        cost_over_time=cost_over_time,
        outcomes=PrintOutcomesRead(
            failed=terminal_counts[PrintJobState.FAILED],
            cancelled=terminal_counts[PrintJobState.CANCELLED],
        ),
        printer_failures=printer_failures,
        printer_filaments=[
            PrinterFilamentStatRead(
                printer_id=printer_id,
                printer_name=printer_name,
                material_type=material,
                material_brand=brand,
                print_count=usage["print_count"],
                total_g=round(usage["total_g"], 2),
            )
            for (printer_id, printer_name, material, brand), usage in sorted(
                printer_filament_acc.items(),
                key=lambda pair: pair[1]["total_g"],
                reverse=True,
            )[:10]
        ],
        data_coverage=PrintDataCoverageRead(
            recorded_time=recorded_time,
            slicer_time=slicer_time,
            recorded_filament=recorded_filament,
            slicer_filament=slicer_filament,
            known_cost=known_cost,
        ),
    )


def _transactional_print_rows(
    session: Session, start_at: datetime | None, end_at: datetime
) -> list[DashboardPrint]:
    scope = live_terminal_prints()
    anchor = scope.selected_columns.occurred_at
    query = scope.with_only_columns(
        col(PrintJob.state),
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
    ).outerjoin(Metadata, col(Metadata.file_id) == col(PrintJob.file_id))
    if start_at is not None:
        query = query.where(anchor >= ensure_utc(start_at).replace(tzinfo=None))
    query = query.where(anchor < ensure_utc(end_at).replace(tzinfo=None))
    return [
        DashboardPrint(*row)
        for row in session.execute(query.order_by(col(PrintJob.id)))
    ]


def _printer_history_rows(printer_id: int, window: StatsWindow):
    anchor = func.coalesce(PrintJob.finished_at, PrintJob.created_at)
    known_revision = and_(
        File.file_type == FileType.GCODE,
        File.sha256 != SENTINEL_FILE_HASH,
        Model.hash != SENTINEL_MODEL_HASH,
    )
    end_at = window.end_at.replace(tzinfo=None)
    query = (
        select(
            PrintJob.id,
            func.coalesce(
                PrintJob.external_display_name, PrintJob.remote_filename
            ).label("filename"),
            PrintJob.state,
            projected_failure_category(),
            anchor.label("occurred_at"),
            case((PrintJob.state == PrintJobState.COMPLETED, PrintJob.cost)).label(
                "cost"
            ),
            case((known_revision, File.id)).label("file_id"),
            case((known_revision, Model.name)).label("model_name"),
            case((known_revision, File.original_filename)).label("revision_filename"),
            case((known_revision, File.version)).label("version"),
            case((known_revision, File.revision_label)).label("revision_label"),
        )
        .select_from(PrintJob)
        .join(Printer, Printer.id == PrintJob.printer_id)
        .outerjoin(PrintFailure, col(PrintFailure.job_id) == col(PrintJob.id))
        .join(File, File.id == PrintJob.file_id)
        .join(Model, and_(Model.id == PrintJob.model_id, Model.id == File.model_id))
        .outerjoin(Collection, Collection.id == Model.collection_id)
        .where(
            PrintJob.printer_id == printer_id,
            col(PrintJob.state).in_(
                (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)
            ),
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


def printer_print_history(
    session: Session,
    printer_id: int,
    window: StatsWindow,
    limit: int,
    offset: int,
) -> PrinterPrintHistoryRead:
    rows = _printer_history_rows(printer_id, window)
    totals = _history_totals(rows)
    total = session.execute(select(*totals).select_from(rows)).mappings().one()
    revision = (
        rows.c.file_id,
        rows.c.model_name,
        rows.c.revision_filename,
        rows.c.version,
        rows.c.revision_label,
    )
    page = (
        session.execute(
            select(*revision, *totals)
            .group_by(*revision)
            .order_by(
                func.max(rows.c.occurred_at).desc(), rows.c.file_id.asc().nulls_last()
            )
            .offset(offset)
            .limit(limit + 1)
        )
        .mappings()
        .all()
    )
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
    query = select(rows)
    if state is not None:
        query = query.where(rows.c.state == PrintJobState(state))
    if revision == "unknown":
        query = query.where(rows.c.file_id.is_(None))
    elif revision is not None:
        query = query.where(rows.c.file_id == revision)
    page = (
        session.execute(
            query.order_by(rows.c.occurred_at.desc(), rows.c.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
        .mappings()
        .all()
    )
    return PrintHistoryJobsRead(
        items=[
            PrintHistoryJobRead.model_validate(
                dict(
                    row,
                    revision=_printed_revision(row),
                    occurred_at=ensure_utc(row["occurred_at"]),
                )
            )
            for row in page[:limit]
        ],
        has_more=len(page) > limit,
    )
