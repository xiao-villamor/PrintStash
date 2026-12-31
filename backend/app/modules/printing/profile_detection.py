"""Create local profiles from parsed slicer metadata."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, TypeVar

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import FilamentProfile, PrinterProfile
from app.db.text_bounds import fits


def _clean(value: object) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _detected(value: object, attribute: Any) -> str | None:
    """A header value the profile column holds, else nothing to detect.

    Detection is a convenience over a free-form slicer comment. A value longer
    than the profile column is not a name a user would pick, so no profile is
    made from it rather than one with a cut name.
    """
    cleaned = _clean(value)
    if cleaned is None or not fits(attribute, cleaned):
        return None
    return cleaned


_Profile = TypeVar("_Profile", FilamentProfile, PrinterProfile)


def _create_or_adopt(
    session: Session, profile: _Profile, find: Callable[[], _Profile | None]
) -> tuple[_Profile, bool]:
    """Insert a detected profile, or adopt the one another writer just made.

    Workers derive G-code concurrently, and two that parse the same printer
    both find no profile and both insert it: the name is unique, so on
    PostgreSQL the second insert failed its whole derivative Job (#633). The
    insert runs in a savepoint, so losing that race keeps the caller's
    transaction and returns the winner's row. Returns ``(profile, created)``.
    """
    try:
        with session.begin_nested():
            session.add(profile)
    except IntegrityError:
        existing = find()
        if existing is None:
            raise
        return existing, False
    session.commit()
    session.refresh(profile)
    return profile, True


def _to_float(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def _infer_cost_per_kg(meta: dict[str, Any]) -> float | None:
    filament_cost = _to_float(meta.get("filament_cost"))
    filament_weight_g = _to_float(meta.get("filament_weight_g"))
    if filament_cost is None or filament_weight_g is None or filament_weight_g <= 0:
        return None
    return round(filament_cost / filament_weight_g * 1000, 4)


def _find_filament_profile(
    session: Session,
    *,
    name: str,
    material_type: str | None,
    material_brand: str | None,
) -> FilamentProfile | None:
    profile = session.exec(
        select(FilamentProfile).where(func.lower(FilamentProfile.name) == name.lower())
    ).first()
    if profile is not None:
        return profile

    if material_type is None:
        return None

    stmt = select(FilamentProfile).where(
        func.lower(FilamentProfile.material_type) == material_type.lower()
    )
    if material_brand is not None:
        stmt = stmt.where(
            func.lower(FilamentProfile.material_brand) == material_brand.lower()
        )
    else:
        stmt = stmt.where(col(FilamentProfile.material_brand).is_(None))
    return session.exec(stmt).first()


def upsert_detected_filament_profile(
    session: Session,
    meta: dict[str, Any],
) -> FilamentProfile | None:
    material_type = _detected(meta.get("material_type"), FilamentProfile.material_type)
    material_brand = _detected(
        meta.get("material_brand"), FilamentProfile.material_brand
    )
    name = material_brand or material_type
    if name is None or not fits(FilamentProfile.name, name):
        return None

    inferred_cost_per_kg = _infer_cost_per_kg(meta)
    profile = _find_filament_profile(
        session,
        name=name,
        material_type=material_type,
        material_brand=material_brand,
    )

    if profile is None:
        profile, created = _create_or_adopt(
            session,
            FilamentProfile(
                name=name,
                material_type=material_type,
                material_brand=material_brand,
                cost_per_kg=inferred_cost_per_kg,
                notes=(
                    "Cost/kg inferred from slicer total filament cost."
                    if inferred_cost_per_kg is not None
                    else None
                ),
            ),
            lambda: _find_filament_profile(
                session,
                name=name,
                material_type=material_type,
                material_brand=material_brand,
            ),
        )
        if created:
            return profile

    changed = False
    if profile.material_type is None and material_type is not None:
        profile.material_type = material_type
        changed = True
    if profile.material_brand is None and material_brand is not None:
        profile.material_brand = material_brand
        changed = True
    if profile.cost_per_kg is None and inferred_cost_per_kg is not None:
        profile.cost_per_kg = inferred_cost_per_kg
        if profile.notes is None:
            profile.notes = "Cost/kg inferred from slicer total filament cost."
        changed = True

    if changed:
        profile.updated_at = utcnow()
        session.add(profile)
        session.commit()
        session.refresh(profile)
    return profile


def _find_printer_profile(
    session: Session,
    *,
    name: str,
    printer_model: str,
) -> PrinterProfile | None:
    profile = session.exec(
        select(PrinterProfile).where(func.lower(PrinterProfile.name) == name.lower())
    ).first()
    if profile is not None:
        return profile
    return session.exec(
        select(PrinterProfile).where(
            func.lower(PrinterProfile.printer_model) == printer_model.lower()
        )
    ).first()


def upsert_detected_printer_profile(
    session: Session,
    meta: dict[str, Any],
) -> PrinterProfile | None:
    printer_model = _detected(meta.get("printer_model"), PrinterProfile.printer_model)
    if printer_model is None:
        return None

    # The full slicer preset name ("Ender-3 V3 SE 0.4 nozzle") names the
    # profile; the bare machine model is kept in printer_model.
    preset_name = (
        _detected(meta.get("printer_preset_name"), PrinterProfile.name) or printer_model
    )
    if not fits(PrinterProfile.name, preset_name):
        return None
    slicer_name = _detected(meta.get("slicer_name"), PrinterProfile.slicer_name)
    nozzle_diameter_mm = _to_float(meta.get("nozzle_diameter_mm"))
    profile = _find_printer_profile(
        session,
        name=preset_name,
        printer_model=printer_model,
    )

    if profile is None:
        profile, created = _create_or_adopt(
            session,
            PrinterProfile(
                name=preset_name,
                printer_model=printer_model,
                slicer_name=slicer_name,
                nozzle_diameter_mm=nozzle_diameter_mm,
            ),
            lambda: _find_printer_profile(
                session, name=preset_name, printer_model=printer_model
            ),
        )
        if created:
            return profile

    changed = False
    if preset_name != printer_model and profile.name.lower() == printer_model.lower():
        # Auto-created before the preset name was parsed — upgrade the default
        # name, but never touch a name the user has customised.
        profile.name = preset_name
        changed = True
    if profile.printer_model is None:
        profile.printer_model = printer_model
        changed = True
    if profile.slicer_name is None and slicer_name is not None:
        profile.slicer_name = slicer_name
        changed = True
    if profile.nozzle_diameter_mm is None and nozzle_diameter_mm is not None:
        profile.nozzle_diameter_mm = nozzle_diameter_mm
        changed = True

    if changed:
        profile.updated_at = utcnow()
        session.add(profile)
        session.commit()
        session.refresh(profile)
    return profile


def upsert_detected_profiles(session: Session, meta: dict[str, Any]) -> None:
    upsert_detected_filament_profile(session, meta)
    upsert_detected_printer_profile(session, meta)
