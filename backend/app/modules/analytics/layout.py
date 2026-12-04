"""Engine-independent column contracts with explicit physical layouts."""

from dataclasses import dataclass
from enum import StrEnum


class Dialect(StrEnum):
    DUCKDB = "duckdb"
    CLICKHOUSE = "clickhouse"


@dataclass(frozen=True)
class ColumnLayout:
    name: str
    logical: str
    duckdb: str
    clickhouse: str
    nullable: bool = True
    clickhouse_codec: str | None = None

    def ddl(self, dialect: Dialect) -> str:
        if dialect is Dialect.CLICKHOUSE:
            data_type = (
                f"Nullable({self.clickhouse})" if self.nullable else self.clickhouse
            )
        else:
            data_type = self.duckdb if self.nullable else f"{self.duckdb} NOT NULL"
        return f"{self.name} {data_type}"


def integer(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "int64", "BIGINT", "Int64", nullable)


def measure(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "float64", "DOUBLE", "Float64", nullable)


def string(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "string", "VARCHAR", "String", nullable)


def timestamp(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(
        name, "timestamp", "TIMESTAMP", "DateTime64(6, 'UTC')", nullable
    )


def boolean(name: str, *, nullable: bool = True) -> ColumnLayout:
    return ColumnLayout(name, "boolean", "BOOLEAN", "Bool", nullable)


IDENTITY_COLUMNS = (
    integer("id", nullable=False),
    ColumnLayout("revision", "int64", "BIGINT", "UInt64", False),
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
# contribute at most one row each. A null state marks a tombstone; the nullable
# physical payload can represent it without manufacturing values.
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
)

TELEMETRY_LEDGER = (
    ColumnLayout("printer_id", "int64", "BIGINT", "Int64", False, "ZSTD"),
    ColumnLayout(
        "sampled_at",
        "timestamp",
        "TIMESTAMP",
        "DateTime64(6, 'UTC')",
        False,
        "DoubleDelta, ZSTD",
    ),
    ColumnLayout(
        "state",
        "string",
        "VARCHAR",
        "Enum8('printing' = 1, 'idle' = 2, 'paused' = 3, 'offline' = 4)",
        False,
    ),
    ColumnLayout("print_job_id", "int64", "BIGINT", "Int64", True, "ZSTD"),
    *(
        ColumnLayout(name, "float64", "DOUBLE", "Float64", True, "Gorilla, ZSTD")
        for name in ("nozzle_c", "bed_c", "chamber_c", "progress", "fan", "speed")
    ),
)


def logical_schema(columns: tuple[ColumnLayout, ...]):
    import ibis

    return ibis.schema(
        {
            column.name: ("" if column.nullable else "!") + column.logical
            for column in columns
        }
    )


def physical_columns(columns: tuple[ColumnLayout, ...], dialect: Dialect) -> str:
    return ",\n".join(column.ddl(dialect) for column in columns)
