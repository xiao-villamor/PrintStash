"""Transactional sources and live row layouts for the Statistics projection."""

from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import Select, String, func, literal, select
from sqlalchemy.orm import aliased
from sqlmodel import col

from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    AnalyticsFactKind,
    Collection,
    FilamentProfile,
    File,
    FileType,
    Model,
    ModelTagLink,
    Printer,
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
    PrintJob,
    PrintTelemetrySummary,
    Tag,
    User,
)
from app.db.scopes import live
from app.modules.analytics.layout import (
    IDENTITY_COLUMNS,
    THERMAL_COLUMNS,
    ColumnLayout,
    boolean,
    integer,
    measure,
    string,
    timestamp,
)
from app.modules.analytics.print_facts import live_terminal_prints


@dataclass(frozen=True)
class FactTable:
    kind: AnalyticsFactKind
    grain: str
    key: Any
    source: Select
    values: tuple[ColumnLayout, ...]

    @property
    def columns(self) -> tuple[ColumnLayout, ...]:
        # A revisioned tombstone has only its identity and presence marker.
        return (
            *IDENTITY_COLUMNS,
            boolean("present", nullable=False),
            *(replace(column, nullable=True) for column in self.values),
        )

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    def rows(self) -> Select:
        return self.source.add_columns(
            self.key.label("id"), literal(True).label("present")
        )

    @property
    def live_check(self) -> str:
        fields = [
            f"{column.name} IS NOT NULL"
            for column in self.values
            if not column.nullable
        ]
        return "CHECK (NOT present OR (" + " AND ".join(fields) + "))"


def _entity(kind, grain, entity, *values, conditions=()):
    return FactTable(
        kind,
        grain,
        col(entity.id),
        select(*(getattr(entity, column.name) for column in values)).where(*conditions),
        values,
    )


_PRINTER = _entity(
    AnalyticsFactKind.PRINTER,
    "one registered printer",
    Printer,
    string("name", nullable=False),
    string("provider", nullable=False),
    conditions=(live(Printer),),
)
_COLLECTION = _entity(
    AnalyticsFactKind.COLLECTION,
    "one collection",
    Collection,
    string("name", nullable=False),
    string("path", nullable=False),
    integer("parent_id"),
    conditions=(live(Collection),),
)

# Sorted tag identities preserve membership without duplicating mutable labels.
_LIVE_TAGS = (
    select(col(Tag.id))
    .select_from(ModelTagLink)
    .join(Tag, col(Tag.id) == col(ModelTagLink.tag_id))
    .where(col(ModelTagLink.model_id) == col(Model.id), live(Tag))
    .correlate(Model)
    .order_by(col(Tag.id))
    .subquery()
)
_TAG_IDS = select(
    func.aggregate_strings(_LIVE_TAGS.c.id.cast(String), ",")
).scalar_subquery()
_MODEL = FactTable(
    AnalyticsFactKind.MODEL,
    "one library Model",
    col(Model.id),
    select(col(Model.name), col(Model.collection_id), _TAG_IDS.label("tag_ids"))
    .select_from(Model)
    .outerjoin(Collection, col(Collection.id) == col(Model.collection_id))
    .where(live(Model), live(Collection), col(Model.hash) != SENTINEL_MODEL_HASH),
    (string("name", nullable=False), integer("collection_id"), string("tag_ids")),
)

_LIVE_ARTIFACT = (
    select(col(File.model_id))
    .join(Model, col(Model.id) == col(File.model_id))
    .outerjoin(Collection, col(Collection.id) == col(Model.collection_id))
    .where(
        live(File),
        live(Model),
        live(Collection),
        col(File.sha256) != SENTINEL_FILE_HASH,
    )
)
_ARTIFACT = FactTable(
    AnalyticsFactKind.ARTIFACT,
    "one stored Artifact",
    col(File.id),
    _LIVE_ARTIFACT.add_columns(
        col(File.file_type), col(File.size_bytes), col(File.uploaded_at)
    ),
    (
        integer("model_id", nullable=False),
        string("file_type", nullable=False),
        integer("size_bytes", nullable=False),
        timestamp("uploaded_at", nullable=False),
    ),
)
_REVISION = FactTable(
    AnalyticsFactKind.REVISION,
    "one G-code Revision",
    col(File.id),
    _LIVE_ARTIFACT.add_columns(
        col(File.version),
        col(File.revision_label),
        col(File.revision_status),
        col(File.is_recommended),
    ).where(col(File.file_type) == FileType.GCODE),
    (
        integer("model_id", nullable=False),
        integer("version", nullable=False),
        string("revision_label"),
        string("revision_status"),
        boolean("is_recommended", nullable=False),
    ),
)
_PROFILE = _entity(
    AnalyticsFactKind.FILAMENT_PROFILE,
    "one local Filament Profile",
    FilamentProfile,
    string("name", nullable=False),
    string("material_type"),
    string("material_brand"),
    measure("cost_per_kg"),
    measure("diameter_mm"),
    integer("spoolman_filament_id"),
)
_USER = _entity(
    AnalyticsFactKind.USER,
    "one user account",
    User,
    string("username", nullable=False),
    boolean("is_active", nullable=False),
    conditions=(live(User),),
)

# Spoolman owns the inventory. Use its most recent locally recorded association
# by print-job ID. A spool with no surviving observation has no projected row.
_NEWER_JOB = aliased(PrintJob)
_SPOOL = FactTable(
    AnalyticsFactKind.SPOOL,
    "one observed Spoolman spool",
    col(PrintJob.spool_id),
    select(
        col(PrintJob.id).label("observed_job_id"),
        col(PrintJob.spool_name),
        col(PrintJob.spool_filament_id),
    ).where(
        col(PrintJob.spool_id).is_not(None),
        live(PrintJob),
        ~select(col(_NEWER_JOB.id))
        .where(
            col(_NEWER_JOB.spool_id) == col(PrintJob.spool_id),
            col(_NEWER_JOB.id) > col(PrintJob.id),
            live(_NEWER_JOB),
        )
        .exists(),
    ),
    (
        integer("observed_job_id", nullable=False),
        string("spool_name"),
        integer("spool_filament_id"),
    ),
)


def _maintenance(kind, grain, entity, *values):
    return FactTable(
        kind,
        grain,
        col(entity.id),
        select(
            col(entity.printer_id), *(getattr(entity, column.name) for column in values)
        )
        .join(Printer, col(Printer.id) == col(entity.printer_id))
        .where(live(Printer), live(entity)),
        (integer("printer_id", nullable=False), *values),
    )


_EVENT = _maintenance(
    AnalyticsFactKind.MAINTENANCE_EVENT,
    "one recorded maintenance event",
    PrinterMaintenanceLog,
    string("category", nullable=False),
    timestamp("performed_at", nullable=False),
    measure("counter_value"),
    string("counter_unit"),
)
_WINDOW = _maintenance(
    AnalyticsFactKind.MAINTENANCE_WINDOW,
    "one maintenance window",
    PrinterMaintenanceWindow,
    timestamp("starts_at", nullable=False),
    timestamp("ends_at", nullable=False),
)
_LIVE_PRINTS = live_terminal_prints().subquery()
_SUMMARY = FactTable(
    AnalyticsFactKind.PRINT_TELEMETRY_SUMMARY,
    "one summarized print",
    col(PrintTelemetrySummary.print_job_id),
    select(
        *(getattr(PrintTelemetrySummary, column.name) for column in THERMAL_COLUMNS)
    ).join(_LIVE_PRINTS, col(PrintTelemetrySummary.print_job_id) == _LIVE_PRINTS.c.id),
    tuple(
        replace(column, nullable=False)
        if column.name in {"samples", "missed_samples"}
        else column
        for column in THERMAL_COLUMNS
    ),
)

STATISTICS_TABLES = (
    _PRINTER,
    _MODEL,
    _COLLECTION,
    _REVISION,
    _PROFILE,
    _SPOOL,
    _USER,
    _ARTIFACT,
    _EVENT,
    _WINDOW,
    _SUMMARY,
)
