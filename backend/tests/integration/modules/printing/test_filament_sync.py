"""Tests for Spoolman → FilamentProfile sync and per-print cost/gram accuracy."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.db.models import FilamentProfile
from app.modules.administration import runtime_config
from app.modules.printing import filament_sync
from app.modules.printing.filament import mm_to_grams
from app.modules.printing.filament_sync import cost_per_kg_from_filament
from app.modules.printing.spoolman import SpoolmanError


def _filament(
    fid,
    name,
    material="PLA",
    vendor="Bambu",
    price=25.0,
    weight=1000.0,
    density=1.24,
    diameter=1.75,
):
    return {
        "id": fid,
        "name": name,
        "material": material,
        "vendor": {"name": vendor},
        "price": price,
        "weight": weight,
        "density": density,
        "diameter": diameter,
    }


def _enable(session: Session):
    runtime_config.set_spoolman_config(session, base_url="http://spoolman.local")
    runtime_config.set_spoolman_enabled(session, True)


def _sync(session: Session, filaments):
    with patch("app.modules.printing.filament_sync.get_spoolman_client") as mock_get:
        mock_get.return_value.list_filaments = AsyncMock(return_value=filaments)
        return asyncio.run(filament_sync.sync_from_spoolman(session))


class TestCostDerivation:
    def test_price_over_weight(self):
        assert cost_per_kg_from_filament({"price": 25.0, "weight": 1000.0}) == 25.0
        assert cost_per_kg_from_filament({"price": 20.0, "weight": 500.0}) == 40.0

    def test_missing_returns_none(self):
        assert cost_per_kg_from_filament({"price": None, "weight": 1000.0}) is None
        assert cost_per_kg_from_filament({"price": 25.0, "weight": 0}) is None


class TestSync:
    @pytest.mark.parametrize("refresh", [False, True])
    def test_bounds_reads_for_shared_names(self, db_session, sql_statements, refresh):
        _enable(db_session)
        inventory = [_filament(i, "Black") for i in range(1, 21)]
        if refresh:
            _sync(db_session, inventory)

        with sql_statements.recording():
            result = _sync(db_session, inventory)

        assert (result.created, result.updated) == ((0, 20) if refresh else (20, 0))
        assert dict(
            db_session.exec(
                select(FilamentProfile.spoolman_filament_id, FilamentProfile.name)
            ).all()
        ) == {1: "Black", **{i: f"Black ({i})" for i in range(2, 21)}}
        assert (
            sum(row.sql.startswith("SELECT") for row in sql_statements.statements) <= 5
        )

    def test_reuses_vacated_names_in_provider_order(self, db_session):
        _enable(db_session)
        _sync(db_session, [_filament(1, "Red"), _filament(2, "Blue")])

        _sync(
            db_session,
            [_filament(2, "Green"), _filament(1, "Blue"), _filament(3, "Red")],
        )

        assert dict(
            db_session.exec(
                select(FilamentProfile.spoolman_filament_id, FilamentProfile.name)
            ).all()
        ) == {1: "Blue", 2: "Green", 3: "Red"}

    def test_adopts_once_per_local_profile(self, db_session):
        _enable(db_session)
        db_session.add(FilamentProfile(name="Blue", material_type="pla"))
        db_session.commit()

        result = _sync(
            db_session,
            [_filament(1, " blue "), _filament(2, "Blue"), _filament(2, "Red")],
        )

        assert (result.adopted, result.created, result.updated) == (1, 1, 1)
        assert dict(
            db_session.exec(
                select(FilamentProfile.spoolman_filament_id, FilamentProfile.name)
            ).all()
        ) == {1: "Blue", 2: "Red"}

    def test_creates_linked_profiles(self, db_session: Session):
        _enable(db_session)
        result = _sync(db_session, [_filament(1, "PLA Basic Black")])
        assert result.created == 1
        prof = db_session.exec(
            select(FilamentProfile).where(FilamentProfile.spoolman_filament_id == 1)
        ).one()
        assert prof.material_type == "PLA"
        assert prof.material_brand == "Bambu"
        assert prof.cost_per_kg == 25.0
        assert prof.density_g_cm3 == 1.24
        assert prof.diameter_mm == 1.75

    def test_adopts_existing_local_preset(self, db_session: Session):
        _enable(db_session)
        db_session.add(FilamentProfile(name="PLA Basic Black", material_type="PLA"))
        db_session.commit()
        result = _sync(db_session, [_filament(7, "PLA Basic Black")])
        assert result.adopted == 1 and result.created == 0
        # No duplicate row — the local one was linked in place.
        rows = db_session.exec(
            select(FilamentProfile).where(FilamentProfile.name == "PLA Basic Black")
        ).all()
        assert len(rows) == 1
        assert rows[0].spoolman_filament_id == 7

    def test_update_is_idempotent(self, db_session: Session):
        _enable(db_session)
        _sync(db_session, [_filament(1, "PLA Black", price=25.0)])
        result = _sync(db_session, [_filament(1, "PLA Black", price=30.0)])
        assert result.updated == 1 and result.created == 0
        prof = db_session.exec(
            select(FilamentProfile).where(FilamentProfile.spoolman_filament_id == 1)
        ).one()
        assert prof.cost_per_kg == 30.0

    def test_removed_filament_is_unlinked_not_deleted(self, db_session: Session):
        _enable(db_session)
        _sync(db_session, [_filament(1, "PLA Black")])
        result = _sync(db_session, [])  # filament gone from Spoolman
        assert result.unlinked == 1
        prof = db_session.exec(
            select(FilamentProfile).where(FilamentProfile.name == "PLA Black")
        ).one()
        assert prof.spoolman_filament_id is None  # reverted to local, still present

    @pytest.mark.parametrize("inventory", [[], [{"name": "Unnamed"}]])
    def test_empty_sync_ignores_a_busy_database(self, tmp_path, inventory):
        engine = create_engine(
            f"sqlite:///{tmp_path / 'busy.sqlite'}", connect_args={"timeout": 0}
        )
        SQLModel.metadata.create_all(engine)
        try:
            with Session(engine) as session, engine.connect() as writer:
                _enable(session)
                writer.exec_driver_sql("BEGIN IMMEDIATE")
                result = _sync(session, inventory)
        finally:
            engine.dispose()

        assert set(result.as_dict().values()) == {0}

    def test_disabled_raises(self, db_session: Session):
        with pytest.raises(SpoolmanError):
            asyncio.run(filament_sync.sync_from_spoolman(db_session))


class TestGramAccuracy:
    def test_density_override_changes_grams(self):
        # Same length, different density → different grams.
        base = mm_to_grams(1000.0, "pla")  # table density 1.24
        denser = mm_to_grams(1000.0, "pla", density_g_cm3=1.30)
        assert denser is not None and base is not None
        assert denser > base

    def test_diameter_override_changes_grams(self):
        thin = mm_to_grams(1000.0, "pla", diameter_mm=1.75)
        thick = mm_to_grams(1000.0, "pla", diameter_mm=2.85)
        assert thick is not None and thin is not None
        assert thick > thin


class TestSpoolCostDerivation:
    @pytest.mark.parametrize(
        "spool,filament,expected",
        [
            ({"price": 10, "initial_weight": 250}, {"price": 15, "weight": 1000}, 40),
            ({"price": 10}, {"price": 15, "weight": 500}, 20),
            ({"initial_weight": 250}, {"price": 15, "weight": 1000}, 15),
            ({"price": 0, "initial_weight": 250}, {"price": 15, "weight": 1000}, 0),
            ({"price": 10}, {"weight": 0}, None),
        ],
    )
    def test_spool_rate_uses_purchase_price_for_its_net_weight(
        self, spool, filament, expected
    ):
        from app.modules.printing.filament_sync import cost_per_kg_from_spool

        assert cost_per_kg_from_spool(spool, filament) == expected
