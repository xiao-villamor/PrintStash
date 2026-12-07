"""Presets learned from slicer metadata, without trampling what a person typed.

Every ingested G-code carries the printer and filament its slicer was configured with,
and PrintStash turns those into local presets so cost and compatibility work out of the
box. The whole risk lives in the *upsert*: a detected value must fill a gap, never
overwrite an operator's own edit. Someone who renamed a preset, corrected its nozzle
size, or typed the real price they paid must still have that value after the next
upload — otherwise the catalogue silently reverts to whatever the last slicer said.

The routers that expose these presets are `integration/api/v1/test_printer_profiles.py`
and `test_filaments.py`.
"""

from __future__ import annotations

from sqlmodel import Session, select

from app.db.models import FilamentProfile, PrinterProfile
from app.modules.printing.profile_detection import (
    upsert_detected_filament_profile,
    upsert_detected_printer_profile,
    upsert_detected_profiles,
)


class TestUpsertDetectedPrinterProfile:
    def test_names_the_preset_after_the_full_slicer_preset(
        self, db_session: Session
    ) -> None:
        upsert_detected_printer_profile(
            db_session,
            {
                "printer_model": "Ender-3 V3 SE",
                "printer_preset_name": "Ender-3 V3 SE 0.4 nozzle",
                "slicer_name": "OrcaSlicer",
                "nozzle_diameter_mm": 0.4,
            },
        )

        row = db_session.exec(select(PrinterProfile)).one()
        assert row.name == "Ender-3 V3 SE 0.4 nozzle"
        assert row.printer_model == "Ender-3 V3 SE"

    def test_upgrades_a_bare_model_name_to_the_preset_name(
        self, db_session: Session
    ) -> None:
        # Auto-created before the preset name was parseable: name == bare model.
        db_session.add(
            PrinterProfile(name="Ender-3 V3 SE", printer_model="Ender-3 V3 SE")
        )
        db_session.commit()

        upsert_detected_printer_profile(
            db_session,
            {
                "printer_model": "Ender-3 V3 SE",
                "printer_preset_name": "Ender-3 V3 SE 0.4 nozzle",
            },
        )

        row = db_session.exec(select(PrinterProfile)).one()
        assert row.name == "Ender-3 V3 SE 0.4 nozzle"

    def test_keeps_a_name_the_operator_chose(self, db_session: Session) -> None:
        db_session.add(
            PrinterProfile(name="My garage Ender", printer_model="Ender-3 V3 SE")
        )
        db_session.commit()

        upsert_detected_printer_profile(
            db_session,
            {
                "printer_model": "Ender-3 V3 SE",
                "printer_preset_name": "Ender-3 V3 SE 0.4 nozzle",
            },
        )

        row = db_session.exec(select(PrinterProfile)).one()
        assert row.name == "My garage Ender", "a rename is a decision, not a gap"

    def test_keeps_values_the_operator_set(self, db_session: Session) -> None:
        db_session.add(
            PrinterProfile(
                name="Voron",
                printer_model="Voron 2.4 350 Klipper",
                slicer_name="ManualSlicer",
                nozzle_diameter_mm=0.6,
            )
        )
        db_session.commit()

        upsert_detected_printer_profile(
            db_session,
            {
                "printer_model": "Voron 2.4 350 Klipper",
                "slicer_name": "OrcaSlicer",
                "nozzle_diameter_mm": 0.4,
            },
        )

        row = db_session.exec(select(PrinterProfile)).one()
        assert row.slicer_name == "ManualSlicer"
        assert row.nozzle_diameter_mm == 0.6

    def test_fills_gaps_on_an_existing_preset(self, db_session: Session) -> None:
        existing = PrinterProfile(
            name="Ender-3",
            printer_model=None,
            slicer_name=None,
            nozzle_diameter_mm=None,
        )
        db_session.add(existing)
        db_session.commit()
        db_session.refresh(existing)

        upsert_detected_printer_profile(
            db_session,
            {
                "printer_model": "Ender-3",
                "printer_preset_name": "Ender-3",
                "slicer_name": "OrcaSlicer",
                "nozzle_diameter_mm": 0.4,
            },
        )

        db_session.refresh(existing)
        assert existing.printer_model == "Ender-3"
        assert existing.slicer_name == "OrcaSlicer"
        assert existing.nozzle_diameter_mm == 0.4

    def test_creates_nothing_without_a_printer_model(self, db_session: Session) -> None:
        assert upsert_detected_printer_profile(db_session, {}) is None
        assert db_session.exec(select(PrinterProfile)).all() == []

    def test_creates_nothing_from_a_printer_model_longer_than_its_column(
        self, db_session: Session
    ) -> None:
        # A free-form header comment can run to any length; PostgreSQL would
        # refuse it in the 128-character column (#633).
        upsert_detected_printer_profile(db_session, {"printer_model": "X" * 200})

        assert db_session.exec(select(PrinterProfile)).all() == []

    def test_names_the_preset_after_the_model_when_the_preset_is_too_long(
        self, db_session: Session
    ) -> None:
        upsert_detected_printer_profile(
            db_session,
            {"printer_model": "Ender-3", "printer_preset_name": "P" * 200},
        )

        assert db_session.exec(select(PrinterProfile.name)).all() == ["Ender-3"]


class TestUpsertDetectedFilamentProfile:
    def test_infers_the_cost_per_kilogram_from_a_print(
        self, db_session: Session
    ) -> None:
        created = upsert_detected_filament_profile(
            db_session,
            {
                "material_type": "PLA",
                "material_brand": "Generic PLA",
                "filament_weight_g": 12.5,
                "filament_cost": 0.35,
            },
        )

        assert created is not None
        assert created.cost_per_kg == 28  # 0.35 for 12.5 g

    def test_keeps_a_cost_the_operator_set(self, db_session: Session) -> None:
        created = upsert_detected_filament_profile(
            db_session,
            {
                "material_type": "PLA",
                "material_brand": "Generic PLA",
                "filament_weight_g": 12.5,
                "filament_cost": 0.35,
            },
        )
        assert created is not None
        created.cost_per_kg = 22
        db_session.add(created)
        db_session.commit()

        updated = upsert_detected_filament_profile(
            db_session,
            {
                "material_type": "PLA",
                "material_brand": "Generic PLA",
                "filament_weight_g": 10,
                "filament_cost": 0.5,
            },
        )

        assert updated is not None
        assert updated.id == created.id
        assert updated.cost_per_kg == 22, "the price someone typed is not a guess"

    def test_names_a_brand_only_preset_after_the_brand(
        self, db_session: Session
    ) -> None:
        created = upsert_detected_filament_profile(
            db_session, {"material_brand": "OnlyBrand"}
        )

        assert created is not None
        assert created.name == "OnlyBrand"
        assert created.material_type is None

    def test_names_a_type_only_preset_after_the_type(self, db_session: Session) -> None:
        created = upsert_detected_filament_profile(db_session, {"material_type": "ABS"})

        assert created is not None
        assert created.name == "ABS"
        assert created.material_brand is None

    def test_fills_gaps_on_an_existing_preset(self, db_session: Session) -> None:
        existing = FilamentProfile(
            name="Generic PLA",
            material_type=None,
            material_brand="Generic PLA",
            cost_per_kg=None,
            notes=None,
        )
        db_session.add(existing)
        db_session.commit()
        db_session.refresh(existing)

        updated = upsert_detected_filament_profile(
            db_session,
            {
                "material_type": "PLA",
                "material_brand": "Generic PLA",
                "filament_weight_g": 10,
                "filament_cost": 0.5,
            },
        )

        assert updated is not None
        assert updated.id == existing.id
        assert updated.material_type == "PLA"
        assert updated.cost_per_kg == 50

    def test_backfills_a_brand_the_name_already_implied(
        self, db_session: Session
    ) -> None:
        existing = FilamentProfile(
            name="BrandX",
            material_type="PLA",
            material_brand=None,
            cost_per_kg=12.0,
            notes="kept",
        )
        db_session.add(existing)
        db_session.commit()
        db_session.refresh(existing)

        updated = upsert_detected_filament_profile(
            db_session, {"material_type": "PLA", "material_brand": "BrandX"}
        )

        assert updated is not None
        assert updated.material_brand == "BrandX"
        assert updated.cost_per_kg == 12.0

    def test_creates_nothing_without_a_material(self, db_session: Session) -> None:
        assert upsert_detected_filament_profile(db_session, {}) is None
        assert db_session.exec(select(FilamentProfile)).all() == []

    def test_ignores_a_brand_longer_than_its_column(self, db_session: Session) -> None:
        upsert_detected_filament_profile(
            db_session, {"material_type": "PLA", "material_brand": "B" * 200}
        )

        row = db_session.exec(select(FilamentProfile)).one()
        assert (row.name, row.material_brand) == ("PLA", None)

    def test_creates_nothing_from_a_type_longer_than_its_column(
        self, db_session: Session
    ) -> None:
        upsert_detected_filament_profile(db_session, {"material_type": "T" * 200})

        assert db_session.exec(select(FilamentProfile)).all() == []


class TestUpsertDetectedProfiles:
    def test_creates_the_printer_preset(self, db_session: Session) -> None:
        upsert_detected_profiles(
            db_session, {"material_type": "PETG", "printer_model": "Prusa MK4"}
        )

        assert (
            db_session.exec(
                select(PrinterProfile).where(
                    PrinterProfile.printer_model == "Prusa MK4"
                )
            ).first()
            is not None
        )

    def test_creates_the_filament_preset(self, db_session: Session) -> None:
        upsert_detected_profiles(
            db_session, {"material_type": "PETG", "printer_model": "Prusa MK4"}
        )

        assert (
            db_session.exec(
                select(FilamentProfile).where(FilamentProfile.material_type == "PETG")
            ).first()
            is not None
        )


class TestConcurrentDetection:
    """Two workers that parse the same printer at once (#633).

    Both find no profile and both insert one; the name is unique, so on
    PostgreSQL the loser's derivative Job failed. The loser now adopts the
    winner's profile and keeps its own transaction.
    """

    @staticmethod
    def _lose_the_race(monkeypatch, module_attr: str, winner) -> None:
        from app.db.session import get_session_factory
        from app.modules.printing import profile_detection

        real = getattr(profile_detection, module_attr)
        calls: list[int] = []

        def find(session, **criteria):  # type: ignore[no-untyped-def]
            calls.append(1)
            if len(calls) == 1:
                with get_session_factory().session() as other:
                    other.add(winner())
                    other.commit()
                return None
            return real(session, **criteria)

        monkeypatch.setattr(profile_detection, module_attr, find)

    def test_adopts_a_printer_profile_another_writer_created(
        self, db_session: Session, monkeypatch
    ) -> None:
        self._lose_the_race(
            monkeypatch,
            "_find_printer_profile",
            lambda: PrinterProfile(name="Ender-3", printer_model="Ender-3"),
        )

        profile = upsert_detected_printer_profile(
            db_session, {"printer_model": "Ender-3"}
        )

        assert [row.id for row in db_session.exec(select(PrinterProfile))] == [
            profile.id if profile else None
        ]

    def test_keeps_the_callers_transaction_after_losing_the_race(
        self, db_session: Session, monkeypatch
    ) -> None:
        self._lose_the_race(
            monkeypatch,
            "_find_filament_profile",
            lambda: FilamentProfile(name="PLA", material_type="PLA"),
        )
        db_session.add(PrinterProfile(name="Staged by the caller"))

        upsert_detected_filament_profile(db_session, {"material_type": "PLA"})
        db_session.commit()

        assert db_session.exec(select(PrinterProfile.name)).all() == [
            "Staged by the caller"
        ]
