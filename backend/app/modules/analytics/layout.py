"""Logical column contracts with their DuckDB storage types."""

import json
from collections.abc import Iterable
from dataclasses import dataclass

from app.core.telemetry_sampling import LEGACY_SAMPLE_SECONDS

# A list of ids bound as one JSON text. DuckDB converts a Python list parameter
# element by element: 256 ids took about 28 ms to bind against 3 ms for the
# whole lookup, once per projection batch.
ID_LIST = "CAST(?::JSON AS BIGINT[])"


def id_list(ids: Iterable[int]) -> str:
    """The parameter for ``ID_LIST``."""
    return json.dumps([int(id) for id in ids])


@dataclass(frozen=True)
class ColumnLayout:
    name: str
    logical: str
    duckdb: str
    nullable: bool = True

    def ddl(self) -> str:
        data_type = self.duckdb if self.nullable else f"{self.duckdb} NOT NULL"
        return f"{self.name} {data_type}"


def integer(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "int64", "BIGINT", nullable)


def measure(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "float64", "DOUBLE", nullable)


def string(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "string", "VARCHAR", nullable)


def timestamp(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "timestamp", "TIMESTAMP", nullable)


def boolean(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "boolean", "BOOLEAN", nullable)


IDENTITY_COLUMNS = (
    integer("id", nullable=False),
    integer("revision", nullable=False),
)


THERMAL_COLUMNS = (
    integer("samples"),
    integer("missed_samples"),
    measure("nozzle_peak_c"),
    measure("nozzle_mean_c"),
    measure("bed_peak_c"),
    measure("bed_mean_c"),
    measure("chamber_peak_c"),
    measure("chamber_mean_c"),
    measure("nozzle_mean_deviation_c"),
    measure("bed_mean_deviation_c"),
    integer("nozzle_heatup_seconds"),
    integer("bed_heatup_seconds"),
)

# One terminal print_jobs row, keyed by id. Metadata and the thermal summary
# contribute at most one row each. A null state marks a tombstone, or a dispatch
# that never became a print when ``dispatch_ended_at`` is set; the nullable
# physical payload can represent both without manufacturing values.
PRINT_FACT = (
    *IDENTITY_COLUMNS,
    integer("printer_id"),
    string("printer_name"),
    timestamp("occurred_at"),
    string("state"),
    measure("filament_g"),
    measure("cost"),
    integer("model_id"),
    string("material_type"),
    timestamp("started_at"),
    *THERMAL_COLUMNS,
    string("source"),
    integer("file_id"),
    integer("gcode_revision_id"),
    integer("batch_id"),
    integer("spool_id"),
    integer("spool_filament_id"),
    integer("requested_by"),
    timestamp("created_at"),
    timestamp("finished_at"),
    integer("actual_duration_s"),
    measure("filament_used_g"),
    measure("progress"),
    integer("dispatch_attempts"),
    string("production_currency"),
    measure("production_material_cost"),
    measure("production_machine_cost"),
    measure("production_total_cost"),
    boolean("production_cost_estimated"),
    integer("estimated_time_s"),
    measure("filament_weight_g"),
    measure("layer_height_mm"),
    measure("nozzle_diameter_mm"),
    measure("infill_percent"),
    integer("wall_loops"),
    boolean("support_material"),
    measure("nozzle_temperature_c"),
    measure("bed_temperature_c"),
    string("slicer_name"),
    string("slicer_version"),
    string("material_brand"),
    string("recorded_printer_name"),
    measure("production_material_per_kg"),
    string("production_rate_currency"),
    string("failure_category"),
    # Set for every job PrintStash dispatched. Without a state, nothing printed.
    timestamp("dispatch_ended_at"),
)

# Coverage is counted in slots of this length, the interval every sample had
# before it became configurable; every interval is a whole number of slots.
SAMPLE_SECONDS = LEGACY_SAMPLE_SECONDS
TELEMETRY_TARGET_COLUMNS = ("nozzle_target_c", "bed_target_c")

TELEMETRY_LEDGER = (
    integer("printer_id", nullable=False),
    timestamp("sampled_at", nullable=False),
    string("state", nullable=False),
    integer("print_job_id"),
    *(
        measure(name)
        for name in (
            "nozzle_c",
            "bed_c",
            "chamber_c",
            "progress",
            "fan",
            "speed",
            *TELEMETRY_TARGET_COLUMNS,
        )
    ),
    # How long this sample covers: the sampling interval when it was taken.
    # Null on rows from before the interval was configurable, which were 5 s.
    integer("cadence_seconds"),
)


def logical_schema(columns: tuple[ColumnLayout, ...]):
    import ibis

    return ibis.schema(
        {
            column.name: ("" if column.nullable else "!") + column.logical
            for column in columns
        }
    )


def physical_columns(columns: tuple[ColumnLayout, ...]) -> str:
    return ",\n".join(column.ddl() for column in columns)
