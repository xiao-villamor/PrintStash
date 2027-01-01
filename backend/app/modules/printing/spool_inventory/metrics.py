"""Per-scrape gauges for the administrator-only inventory endpoint."""

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sqlmodel import Session, select

from app.db.models import LocalSpool
from app.db.stored_ids import stored_id
from app.modules.printing.spool_inventory import ledger, specifications


def render(session: Session) -> bytes:
    registry = CollectorRegistry()

    def gauge(name: str, help_text: str) -> Gauge:
        return Gauge(
            f"printstash_spool_{name}", help_text, ("spool_id",), registry=registry
        )

    active = ledger.active_usage(session)
    live = gauge("in_progress_grams", "Measured grams on active single-roll prints.")
    remaining = gauge("remaining_grams", "Filament left on the roll in grams.")
    used = gauge(
        "used_grams", "Starting weight minus remaining weight, floored at zero."
    )
    length = gauge(
        "remaining_meters",
        "Remaining length for rolls with known density and diameter.",
    )
    archived = gauge("archived", "One for archived rolls, zero for active stock.")
    for spool in session.exec(select(LocalSpool)):
        key = str(stored_id(spool))
        live.labels(key).set(active.get(stored_id(spool), 0))
        remaining.labels(key).set(spool.remaining_mg / 1000)
        used.labels(key).set(max(0, spool.initial_mg - spool.remaining_mg) / 1000)
        archived.labels(key).set(int(spool.archived))
        specs = specifications.properties(spool)
        meters = specs.length_m(spool.remaining_mg / 1000) if specs else None
        if meters is not None:
            length.labels(key).set(meters)
    return generate_latest(registry)
