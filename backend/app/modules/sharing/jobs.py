"""Closed print requests are deleted hourly once their retention period ends."""

from __future__ import annotations

from app.db.models import JobKind
from app.modules.work.sources import fixed, scheduled

from .request_desk import prune_closed


def definitions():
    return [
        scheduled(
            JobKind.SHARING_REQUEST_RETENTION,
            cron=fixed("20 * * * *"),
            run=prune_closed,
            label="Print request retention",
        )
    ]
