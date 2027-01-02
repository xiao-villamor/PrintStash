"""Realtime notices: Job changes, derivative changes and Model changes.

A notice carries ids and a hint, never data a reader needs authorization
for: the client refetches through the authorized endpoints. Channels:

- ``jobs:<user id>``: the owner's Jobs changed;
- ``work:admin``: any Job changed (the admin Background work page);
- ``model:<model id>``: a derivative of one of the Model's Artifacts changed, or
  a finished print changed the Model itself.

Publication goes through the process's bound publisher (in memory, or
``pg_notify`` from a worker) and is dropped when none is bound.
"""

from __future__ import annotations

from typing import Any, Protocol

from app.core.logging import get_logger
from app.db.models import DerivativeKind, DerivativeState, JobKind
from app.schemas.jobs import JobStatus

logger = get_logger(__name__)


class Publisher(Protocol):
    def publish_threadsafe(self, channel: str, payload: dict[str, Any]) -> None: ...


_publisher: Publisher | None = None


def bind(publisher: Publisher | None) -> None:
    global _publisher
    _publisher = publisher


def _publish(channel: str, payload: dict[str, Any]) -> None:
    publisher = _publisher
    if publisher is None:
        return
    try:
        publisher.publish_threadsafe(channel, payload)
    except Exception:  # noqa: BLE001 - realtime delivery is best effort
        logger.warning("work event publication failed", extra={"channel": channel})


POLICY_CHANNEL = "derivatives:policy"


def derivative_policy_changed() -> None:
    _publish(POLICY_CHANNEL, {"type": "derivative_policy"})


def job_changed(status: JobStatus) -> None:
    notice = {
        "type": "job",
        "job_id": status.job_id,
        "kind": status.kind,
        "state": status.state,
        "progress": status.progress,
        # The admin socket also carries maintenance absent from the default
        # Tasks list. Tell that reader whether its snapshot can have changed.
        "task_visible": status.owner_user_id is not None
        or status.kind == JobKind.BACKUPS_AUTOMATIC,
    }
    if status.owner_user_id is not None:
        _publish(f"jobs:{status.owner_user_id}", notice)
    _publish("work:admin", notice)


INVENTORY_CHANNEL = "inventory:changed"
SPOOL_CHANNEL = "inventory:spools"


def spool_changed(spool_id: int, *, added: bool) -> None:
    _publish(SPOOL_CHANNEL, {"id": spool_id, "added": added})


def inventory_changed() -> None:
    _publish(INVENTORY_CHANNEL, {"type": "inventory_changed"})


ANALYTICS_CHANNEL = "analytics:changed"
ANALYTICS_INSIGHTS_CHANNEL = "analytics:insights"


def analytics_changed() -> None:
    _publish(ANALYTICS_CHANNEL, {"type": "analytics_changed"})


def analytics_insights_changed() -> None:
    _publish(ANALYTICS_INSIGHTS_CHANNEL, {"type": "analytics_insights_changed"})


def printer_telemetry_changed(printer_id: int) -> None:
    _publish(
        f"telemetry:printer:{printer_id}",
        {"type": "telemetry", "printer_id": printer_id},
    )


def derivative_changed(
    *, model_id: int, file_id: int, kind: DerivativeKind, state: DerivativeState
) -> None:
    _publish(
        f"model:{model_id}",
        {
            "type": "derivative",
            "model_id": model_id,
            "file_id": file_id,
            "kind": kind,
            "state": state,
        },
    )


def model_changed(model_id: int) -> None:
    """Tell open pages that a Model changed without its reader. Call after commit."""
    _publish(f"model:{model_id}", {"type": "model", "model_id": model_id})
