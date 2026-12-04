"""Keyset reads over a single printer's projected terminal jobs."""

from dataclasses import dataclass
from datetime import datetime

from app.core.time import ensure_utc
from app.db.models import PrintJobState

_COLUMNS = "id, model_id, occurred_at, state, material_type"


@dataclass(frozen=True)
class PrintCursor:
    occurred_at: datetime
    job_id: int


@dataclass(frozen=True)
class ProjectedPrint:
    id: int
    model_id: int
    occurred_at: datetime
    state: PrintJobState
    material_type: str | None

    @property
    def cursor(self) -> PrintCursor:
        return PrintCursor(self.occurred_at, self.id)


def _records(rows) -> list[ProjectedPrint]:
    return [
        ProjectedPrint(
            job_id, model_id, ensure_utc(occurred), PrintJobState(state), material
        )
        for job_id, model_id, occurred, state, material in rows
    ]


def duck_printer_job_page(
    engine, printer_id: int, limit: int, after: PrintCursor | None = None
) -> list[ProjectedPrint]:
    values: list[object] = [printer_id]
    seek = ""
    if after is not None:
        seek = "AND (occurred_at, id) < (?::TIMESTAMP, ?::BIGINT)"
        values.extend(
            (ensure_utc(after.occurred_at).replace(tzinfo=None), after.job_id)
        )
    return _records(
        engine.execute(
            f"""
        SELECT {_COLUMNS} FROM print_job
        WHERE printer_id = ? AND state IS NOT NULL {seek}
        ORDER BY occurred_at DESC, id DESC LIMIT ?
        """,
            [*values, limit],
        ).fetchall()
    )


def clickhouse_printer_job_page(
    client, printer_id: int, limit: int, after: PrintCursor | None = None
) -> list[ProjectedPrint]:
    parameters: dict[str, int | str] = {"printer": printer_id, "limit": limit}
    seek = ""
    if after is not None:
        seek = "AND (occurred_at, id) < (toDateTime64(%(before)s, 6, 'UTC'), %(job)s)"
        parameters.update(
            before=ensure_utc(after.occurred_at)
            .replace(tzinfo=None)
            .isoformat(sep=" "),
            job=after.job_id,
        )
    return _records(
        client.query(
            f"""
        SELECT {_COLUMNS} FROM analytics_print_job FINAL
        WHERE printer_id = %(printer)s AND sign = 1 AND state IS NOT NULL {seek}
        ORDER BY occurred_at DESC, id DESC LIMIT %(limit)s
        """,
            parameters=parameters,
            settings={"use_skip_indexes_if_final": 1},
        ).result_rows
    )
