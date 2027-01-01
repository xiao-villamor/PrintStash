"""Printer visibility, material assignments and reproducible slicing profiles."""

import pytest

from app.core.errors import OperationError
from app.db.models import MaterialSource, PrinterRole
from app.modules.slicing import configuration, provider
from tests.factories.printers import build_material_slot, build_printer_tool
from tests.factories.slicing import CONFIG, PROFILE, slice_input


@pytest.fixture
def catalog():
    return provider.Catalog.model_validate_json(CONFIG.read_bytes())


def _request(**selection):
    item = slice_input(1, 2, 3, "a" * 64)
    return item.model_copy(
        update={"configuration": item.configuration.model_copy(update=selection)}
    )


class TestSlicingInventory:
    def test_only_exposes_permitted_printers(
        self, db_session, make_user, make_printer, grant_printer_role, catalog
    ):
        user = make_user()
        printer = make_printer(model_name=PROFILE.machine_model)
        grant_printer_role(user, printer, PrinterRole.VIEW)
        build_printer_tool(db_session, printer)
        build_material_slot(db_session, printer)
        build_material_slot(db_session, printer, slot_key="empty", state="empty")
        build_material_slot(
            db_session,
            printer,
            slot_key="untrusted",
            source=MaterialSource.MOONRAKER_SPOOLMAN,
        )
        build_printer_tool(db_session, make_printer(model_name=PROFILE.machine_model))

        result = configuration.profiles(
            db_session, user, catalog, include_printers=True
        )

        assert [p.id for p in result.printers] == [printer.id]
        assert result.printers[0].profile_ids == (PROFILE.id,)
        assert [f.material for f in result.printers[0].feeds] == ["PLA"]

    def test_excludes_inventory_without_printer_scope(
        self, db_session, make_user, make_printer, make_filament_profile, catalog
    ):
        user = make_user(superuser=True)
        make_printer()
        make_filament_profile()

        result = configuration.profiles(
            db_session, user, catalog, include_printers=False
        )

        assert result.profiles == (PROFILE,)
        assert result.printers == result.filaments == ()

    def test_loads_a_fleet_in_three_queries(
        self, db_session, make_user, make_printer, catalog, sql_statements
    ):
        user = make_user(superuser=True)
        build_printer_tool(db_session, make_printer(model_name=PROFILE.machine_model))
        build_printer_tool(db_session, make_printer(model_name=PROFILE.machine_model))
        build_printer_tool(db_session, make_printer(model_name=PROFILE.machine_model))
        db_session.refresh(user)

        with sql_statements.recording():
            result = configuration.profiles(
                db_session, user, catalog, include_printers=True
            )

        assert len(result.printers) == 3
        assert sql_statements.count == 3


class TestSlicingConfiguration:
    def test_refuses_a_layer_outside_the_selected_nozzle_range(
        self, db_session, make_user, catalog
    ):
        data = catalog.model_dump(mode="json")
        data["profiles"][0]["layer_heights_mm"] = [0.2, 0.24]
        limited = provider.Catalog.model_validate(data)
        settings = PROFILE.defaults.model_copy(update={"layer_height": 0.12})
        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session, make_user(), _request(settings=settings), limited
            )

    def test_rejects_an_unavailable_machine(
        self, db_session, make_user, make_printer, catalog
    ):
        user = make_user()
        printer = make_printer(model_name=PROFILE.machine_model)
        build_printer_tool(db_session, printer)
        with pytest.raises(OperationError, match="printer_permission_denied"):
            configuration.plan(
                db_session, user, _request(printer_id=printer.id), catalog
            )

    @pytest.mark.parametrize(
        ("model", "nozzle"),
        [("Other", 0.4), ("Test printer", 0.6), ("Test printer", None)],
    )
    def test_rejects_incompatible_printer(
        self, db_session, make_user, make_printer, catalog, model, nozzle
    ):
        user = make_user(superuser=True)
        printer = make_printer(model_name=model)
        build_printer_tool(db_session, printer, nozzle_diameter_mm=nozzle)
        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session, user, _request(printer_id=printer.id), catalog
            )

    @pytest.mark.parametrize(("material", "diameter"), [("PETG", 1.75), ("PLA", 2.85)])
    def test_rejects_incompatible_inventory(
        self, db_session, make_user, make_filament_profile, catalog, material, diameter
    ):
        user = make_user(superuser=True)
        filament = make_filament_profile(material=material, diameter_mm=diameter)
        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session, user, _request(filament_profile_id=filament.id), catalog
            )

    def test_rejects_a_replaced_or_unloaded_feed(
        self, db_session, make_user, make_printer, catalog
    ):
        user = make_user(superuser=True)
        printer = make_printer(model_name=PROFILE.machine_model)
        build_printer_tool(db_session, printer)
        build_material_slot(db_session, printer, material_type="PETG")
        choice = configuration.profiles(
            db_session, user, catalog, include_printers=True
        ).printers[0]
        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session,
                user,
                _request(printer_id=printer.id, feed_id=choice.feeds[0].id),
                catalog,
            )

    def test_disallows_a_stale_provider_feed(
        self, db_session, make_user, make_printer, catalog
    ):
        user = make_user(superuser=True)
        printer = make_printer(model_name=PROFILE.machine_model)
        build_printer_tool(db_session, printer)
        build_material_slot(
            db_session, printer, source=MaterialSource.BAMBU_AMS, observed_at=None
        )
        with pytest.raises(OperationError, match="slicing_spool_changed"):
            configuration.plan(
                db_session,
                user,
                _request(
                    printer_id=printer.id,
                    feed_id=f"{MaterialSource.BAMBU_AMS.value}:slot0",
                ),
                catalog,
            )

    def test_refuses_a_conflicting_machine_profile(
        self, db_session, make_user, make_printer, make_printer_profile, catalog
    ):
        user = make_user(superuser=True)
        machine = make_printer_profile(
            printer_model=PROFILE.machine_model, nozzle_diameter_mm=0.4
        )
        printer = make_printer(model_name="Another printer", cost_profile_id=machine.id)

        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session, user, _request(printer_id=printer.id), catalog
            )

    def test_freezes_the_loaded_spool_rate(
        self,
        db_session,
        make_user,
        make_printer,
        make_printer_profile,
        make_filament_profile,
        catalog,
    ):
        user = make_user(superuser=True)
        machine = make_printer_profile(
            printer_model=PROFILE.machine_model, nozzle_diameter_mm=0.4
        )
        printer = make_printer(cost_profile_id=machine.id)
        filament = make_filament_profile(
            material="pla", spoolman_filament_id=91, cost_per_kg=19.5
        )
        build_material_slot(db_session, printer, spool_id=7, spool_filament_id=91)
        choice = configuration.profiles(
            db_session, user, catalog, include_printers=True
        ).printers[0]

        plan = configuration.plan(
            db_session,
            user,
            _request(
                printer_id=printer.id,
                feed_id=choice.feeds[0].id,
                spool_id=choice.feeds[0].spool_id,
            ),
            catalog,
        )

        assert plan.target is not None
        assert plan.target.feed is not None
        assert plan.target.filament is not None
        assert plan.target.printer_profile_id == machine.id
        assert plan.target.feed.spool_id == 7
        assert plan.target.filament.id == filament.id
        assert plan.target.filament.cost_per_kg == 19.5

    @pytest.mark.parametrize(
        "selection", [{"profile_sha256": "c" * 64}, {"profile_id": "unavailable"}]
    )
    def test_refuses_a_replaced_preset(self, db_session, make_user, catalog, selection):
        with pytest.raises(OperationError, match="slicing_profile_changed"):
            configuration.plan(db_session, make_user(), _request(**selection), catalog)
