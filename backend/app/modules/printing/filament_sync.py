"""Sync Spoolman filaments into local FilamentProfile presets.

One-directional, Spoolman → PrintStash: Spoolman is the source of truth for
filament *types* (material, vendor, price, density, diameter), so a synced
``FilamentProfile`` is a read-only mirror keyed by ``spoolman_filament_id``.
This removes the "same filament maintained in two apps" drift the integration
otherwise invites, while local-only presets (no link) stay editable for installs
that don't run Spoolman.

Mapping (Spoolman ``filament`` → ``FilamentProfile``):
- ``name``            → ``name``
- ``material``        → ``material_type``
- ``vendor.name``     → ``material_brand``
- ``price``/``weight``→ ``cost_per_kg`` (price is per full spool of net ``weight`` g)
- ``density``         → ``density_g_cm3``
- ``diameter``        → ``diameter_mm``
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from math import isfinite
from typing import Any, Optional

from sqlalchemy import text
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import FilamentProfile
from app.db.setup_state import spoolman_enabled
from app.db.transactions import begin_write
from app.modules.printing.spoolman import (
    SpoolmanError,
    SpoolmanFailure,
    get_spoolman_client,
)

logger = get_logger(__name__)


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    adopted: int = 0
    unlinked: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "created": self.created,
            "updated": self.updated,
            "adopted": self.adopted,
            "unlinked": self.unlinked,
        }


def _cost_per_kg(price: Any, weight: Any) -> float | None:
    if not isinstance(price, (int, float)) or not isinstance(weight, (int, float)):
        return None
    if not isfinite(price) or not isfinite(weight) or price < 0 or weight <= 0:
        return None
    result = price / weight * 1000
    return round(result, 4) if isfinite(result) else None


def cost_per_kg_from_filament(filament: dict[str, Any]) -> float | None:
    """Normalize the price of a full roll using its nominal net weight."""
    return _cost_per_kg(filament.get("price"), filament.get("weight"))


def cost_per_kg_from_spool(
    spool: dict[str, Any], filament: dict[str, Any]
) -> float | None:
    """Use the actual purchase price when the spool provides one."""
    price = spool.get("price")
    if price is None:
        return cost_per_kg_from_filament(filament)
    weight = spool.get("initial_weight")
    return _cost_per_kg(price, filament.get("weight") if weight is None else weight)


def _norm(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _unique_name(names: set[str], base: str) -> str:
    """Return ``base`` or a ``base (2)`` style suffix so the unique name holds."""
    name = base
    suffix = 2
    while name in names:
        name = f"{base} ({suffix})"
        suffix += 1
    names.add(name)
    return name


def _local_presets(
    session: Session, names: set[str]
) -> dict[tuple[str, str], deque[FilamentProfile]]:
    local: defaultdict[tuple[str, str], deque[FilamentProfile]] = defaultdict(deque)
    for row in session.exec(
        select(FilamentProfile).where(
            col(FilamentProfile.spoolman_filament_id).is_(None)
        )
    ):
        names.add(row.name)
        local[_norm(row.name), _norm(row.material_type)].append(row)
    return local


def _has_linked_presets(session: Session) -> bool:
    linked = col(FilamentProfile.spoolman_filament_id).is_not(None)
    return (
        session.exec(select(FilamentProfile.id).where(linked).limit(1)).first()
        is not None
    )


def _hold_presets(session: Session) -> None:
    """Keep every other preset writer out, so names stay free until the commit.

    PostgreSQL needs the table: row locks do not stop a preset someone creates
    meanwhile, and waiting for one hides the rows its owner inserted.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.connection().execute(
            text("LOCK TABLE filament_profiles IN EXCLUSIVE MODE")
        )
    else:
        begin_write(session, immediate=True)


async def sync_from_spoolman(session: Session) -> SyncResult:
    """Pull Spoolman filaments and reconcile local presets.

    Raises :class:`SpoolmanError` when disabled or unreachable so the caller can
    surface a clear message; never partially commits a single filament.
    """
    if not spoolman_enabled(session):
        raise SpoolmanError("Spoolman is not enabled", code=SpoolmanFailure.DISABLED)

    client = get_spoolman_client(session)
    filaments = [
        filament
        for filament in await client.list_filaments()
        if filament.get("id") is not None
    ]

    if not filaments and not _has_linked_presets(session):
        session.commit()
        return SyncResult()

    _hold_presets(session)
    linked = session.exec(
        select(FilamentProfile).where(
            col(FilamentProfile.spoolman_filament_id).is_not(None)
        )
    ).all()
    by_id: dict[int, FilamentProfile] = {}
    names = {row.name for row in linked}
    for row in linked:
        assert row.spoolman_filament_id is not None
        by_id.setdefault(row.spoolman_filament_id, row)
    local: dict[tuple[str, str], deque[FilamentProfile]] | None = None

    result = SyncResult()
    seen_ids: set[int] = set()

    for filament in filaments:
        fid = int(filament["id"])
        if fid in seen_ids:
            session.flush()
        seen_ids.add(fid)

        vendor = filament.get("vendor") or {}
        name = (filament.get("name") or "").strip() or f"Spoolman filament {fid}"
        material = (filament.get("material") or "").strip() or None
        brand = (vendor.get("name") or "").strip() or None
        cost = cost_per_kg_from_filament(filament)
        density = filament.get("density")
        diameter = filament.get("diameter")

        profile = by_id.get(fid)
        renamed = False
        adopted = False
        if profile is None:
            # First sync: adopt an existing local preset that clearly refers to
            # the same filament (name + material) rather than creating a dup.
            if local is None:
                local = _local_presets(session, names)
            candidates = local.get((_norm(name), _norm(material)))
            if candidates:
                profile = candidates.popleft()
                adopted = True

        if profile is None:
            profile = FilamentProfile(name=_unique_name(names, name))
            result.created += 1
        else:
            # Keep the unique-name invariant if Spoolman renamed the filament.
            if _norm(profile.name) != _norm(name):
                if local is None:
                    local = _local_presets(session, names)
                names.remove(profile.name)
                replacement = _unique_name(names, name)
                renamed = replacement != profile.name
                profile.name = replacement
            if adopted:
                result.adopted += 1
            else:
                result.updated += 1

        profile.spoolman_filament_id = fid
        profile.material_type = material
        profile.material_brand = brand
        if cost is not None:
            profile.cost_per_kg = cost
        profile.density_g_cm3 = float(density) if density else None
        profile.diameter_mm = float(diameter) if diameter else None
        profile.updated_at = utcnow()
        session.add(profile)
        by_id[fid] = profile
        if renamed:
            session.flush()

    # Filaments removed in Spoolman: unlink (revert to editable local), never
    # delete — the preset may still back historical prints and cost figures.
    for orphan in linked:
        if orphan.spoolman_filament_id not in seen_ids:
            orphan.spoolman_filament_id = None
            orphan.updated_at = utcnow()
            session.add(orphan)
            result.unlinked += 1

    session.commit()
    logger.info("Spoolman filament sync: %s", result.as_dict())
    return result
