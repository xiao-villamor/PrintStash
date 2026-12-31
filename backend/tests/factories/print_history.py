"""Skewed, timestamp-ordered PrintJob history for read and write comparisons."""

from datetime import datetime, timedelta

from app.db.models import File, PrintJobState


def print_history_rows(
    files: list[File], printer_ids: list[int], indices: range, start: datetime
):
    """Populate ten Models and printers, including soft-deletes and failed prints."""
    for i in indices:
        file = files[i % 10 if i % 4 else 0]
        printer = printer_ids[(i // 5) % 10 if i % 5 == 0 else 0]
        at = start + timedelta(minutes=i)
        yield dict(
            file_id=file.id,
            model_id=file.model_id,
            printer_id=printer,
            remote_filename=f"job-{i}.gcode",
            created_at=at,
            finished_at=at + timedelta(seconds=12),
            state=PrintJobState.FAILED if i % 10 == 3 else PrintJobState.COMPLETED,
            deleted_at=at if i % 20 == 19 else None,
        )
