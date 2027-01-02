"""Builder for a filament roll PrintStash keeps itself."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlmodel import Session

from app.db.models import LocalSpool, LocalSpoolMovement, SpoolMovementKind
from app.modules.printing.spool_inventory import source
from tests.factories._support import nth, reject_aliases, save, unique_hash


def build_local_spool(
    session: Session,
    name: str | None = None,
    *,
    remaining_g: int = 1000,
    **overrides: Any,
) -> LocalSpool:
    """A roll with the opening movement that explains its balance.

    The installation switches to the local inventory with it, as it does when an
    administrator adds the first roll.
    """
    reject_aliases(overrides, {"remaining_mg": "remaining_g"})
    overrides.setdefault("material", "PLA")
    overrides.setdefault("initial_mg", 1_000_000)
    source.activate_local(source.lock(session))
    balance = remaining_g * 1000
    spool = save(
        session,
        LocalSpool(
            name=name if name is not None else f"Roll {nth('local_spool')}",
            remaining_mg=balance,
            **overrides,
        ),
    )
    assert spool.id is not None
    save(
        session,
        LocalSpoolMovement(
            spool_id=spool.id,
            kind=SpoolMovementKind.OPENING,
            delta_mg=balance,
            balance_mg=balance,
            reason="Opening balance",
            operation_id=str(uuid4()),
            request_digest=unique_hash("local_spool_movement"),
        ),
    )
    session.refresh(spool)
    return spool
