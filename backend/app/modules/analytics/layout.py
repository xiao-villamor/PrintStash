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


def measure(name: str) -> ColumnLayout:
    return ColumnLayout(name, "float64", "DOUBLE", "Float64")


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

PRINT_FACT = (
    integer("id", nullable=False),
    ColumnLayout("revision", "int64", "BIGINT", "UInt64", False),
    integer("printer_id"),
    ColumnLayout("printer_name", "string", "VARCHAR", "String"),
    ColumnLayout("occurred_at", "timestamp", "TIMESTAMP", "DateTime64(6, 'UTC')"),
    ColumnLayout("state", "string", "VARCHAR", "String"),
    measure("filament_g"),
    measure("cost"),
    integer("model_id"),
    ColumnLayout("material_type", "string", "VARCHAR", "String"),
    ColumnLayout("started_at", "timestamp", "TIMESTAMP", "DateTime64(6, 'UTC')"),
    *THERMAL_COLUMNS,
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
