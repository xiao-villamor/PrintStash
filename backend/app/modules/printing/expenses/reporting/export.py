"""A small, allowlisted portable report bundle from the same SQL projection."""

import csv
from collections.abc import Iterable
from dataclasses import astuple, fields
from datetime import datetime
from decimal import Decimal
from enum import Enum
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

from app.schemas.cost_reports import MAX_EXPORT_BYTES, AttemptReport, ExportManifest

from .facts import Entry, Position, Reading
from .read import Snapshot, too_large


def _attempt(row: AttemptReport) -> tuple[object, ...]:
    values = row.model_dump()
    values["missing"] = "|".join(row.missing)
    return tuple(values[name] for name in AttemptReport.model_fields)


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Enum):
        return _cell(value.value)
    if not isinstance(value, str):
        raise TypeError("Unexpected report cell")
    if value.startswith(("\r", "\n", "\t")) or value.lstrip().startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + value
    return value


def bundle(snapshot: Snapshot) -> bytes:
    output = BytesIO()
    remaining = MAX_EXPORT_BYTES
    row_counts: dict[str, int] = {}
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:

        def add_csv(
            name: str, header: Iterable[str], rows: Iterable[tuple[object, ...]]
        ) -> None:
            nonlocal remaining
            buffer = StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(header)
            count = 0
            for row in rows:
                writer.writerow(_cell(value) for value in row)
                count += 1
                if buffer.tell() > remaining:
                    raise too_large("cost_report_export_bytes", MAX_EXPORT_BYTES)
            content = buffer.getvalue().encode("utf-8")
            remaining -= len(content)
            if remaining < 0:
                raise too_large("cost_report_export_bytes", MAX_EXPORT_BYTES)
            archive.writestr(name, content)
            row_counts[name] = count

        add_csv(
            "attempts.csv",
            AttemptReport.model_fields,
            (_attempt(item) for item in snapshot.report.attempts),
        )
        add_csv(
            "entries.csv",
            (f.name for f in fields(Entry)),
            (astuple(item) for item in snapshot.entries),
        )
        add_csv(
            "positions.csv",
            (*(f.name for f in fields(Position)), "posted_amount"),
            ((*astuple(item), item.posted_amount) for item in snapshot.positions),
        )
        add_csv(
            "readings.csv",
            (f.name for f in fields(Reading)),
            (astuple(item) for item in snapshot.readings),
        )
        manifest = (
            ExportManifest(
                cut=snapshot.report.cut,
                limits=snapshot.report.limits,
                totals=snapshot.report.totals,
                rows=row_counts,
            )
            .model_dump_json()
            .encode("utf-8")
        )
        if len(manifest) > remaining:
            raise too_large("cost_report_export_bytes", MAX_EXPORT_BYTES)
        archive.writestr("manifest.json", manifest)
    return output.getvalue()
