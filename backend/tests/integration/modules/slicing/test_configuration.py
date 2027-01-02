"""Printer visibility, material assignments and reproducible slicing profiles."""

import pytest

from app.core.errors import OperationError
from app.db.models import MaterialSource, PrinterRole
from app.modules.slicing import configuration, provider
from app.schemas.slicing import SliceInput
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


def _multicolor(catalog, **secondary_fields):
    data = catalog.model_dump(mode="json")
    data["capabilities"] = ["multicolor", "color_paint"]
    base = data["profiles"][0]
    base["multicolor"] = True
    second = {**base, "id": "red", "sha256": "c" * 64, **secondary_fields}
    data["profiles"].append(second)
    request = _request().model_dump(mode="json")
    config = request["configuration"]
    config["filaments"] = [
        {
            "profile_id": base["id"],
            "profile_sha256": base["sha256"],
            "color": "#00C0FF",
        },
        {"profile_id": "red", "profile_sha256": "c" * 64, "color": "#FF0000"},
    ]
    config["objects"][0]["colors"] = [{"first": 0, "last": 2, "filament": 2}]
    return provider.Catalog.model_validate(data), request


def _matched_catalog(catalog, fingerprints):
    options, item = _multicolor(catalog)
    data = options.model_dump(mode="json")
    for profile, digest in zip(
        [data["profiles"][0], data["profiles"][-1]], fingerprints, strict=True
    ):
        if digest:
            profile["palette_compatibility_sha256"] = digest
    return provider.Catalog.model_validate(data), SliceInput.model_validate(item)


class TestPalette:
    def test_accepts_a_shared_palette_fingerprint(self, db_session, make_user, catalog):
        options, item = _matched_catalog(catalog, ["a" * 64, "a" * 64])
        result = configuration.plan(db_session, make_user(), item, options)
        assert result.profile.palette_compatibility_sha256 == "a" * 64

    @pytest.mark.parametrize(
        "fingerprints", [("a" * 64, "b" * 64), (None, "b" * 64), ("a" * 64, None)]
    )
    def test_declines_different_palette_fingerprints(
        self, db_session, make_user, catalog, fingerprints
    ):
        options, item = _matched_catalog(catalog, fingerprints)
        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(db_session, make_user(), item, options)

    def test_freezes_all_assigned_prices(
        self, db_session, make_user, make_printer, make_filament_profile, catalog
    ):
        user = make_user(superuser=True)
        printer = make_printer(model_name=PROFILE.machine_model)
        build_printer_tool(db_session, printer)
        first = make_filament_profile(
            material="PLA", spoolman_filament_id=91, cost_per_kg=15
        )
        second = make_filament_profile(
            material="PLA", spoolman_filament_id=92, cost_per_kg=25
        )
        third = make_filament_profile(material="PLA", cost_per_kg=18)
        build_material_slot(
            db_session, printer, slot_key="A1", spool_id=7, spool_filament_id=91
        )
        build_material_slot(
            db_session, printer, slot_key="A2", spool_id=8, spool_filament_id=92
        )
        catalog, item = _multicolor(catalog)
        options = configuration.profiles(
            db_session, user, catalog, include_printers=True
        )
        feeds = {f.spool_id: f.id for f in options.printers[0].feeds}
        config = item["configuration"]
        config.update(printer_id=printer.id, feed_id=feeds[7], spool_id=7)
        palette = config["filaments"]
        palette[1]["supply"] = {"feed_id": feeds[8], "spool_id": 8}
        palette.append(
            {
                **palette[0],
                "color": "#EECC00",
                "supply": {"filament_profile_id": third.id},
            }
        )

        plan = configuration.plan(
            db_session, user, SliceInput.model_validate(item), catalog
        )

        assert plan.target.filament.id == first.id
        assert plan.additional_materials[0].feed.spool_id == 8
        assert plan.additional_materials[0].filament.id == second.id
        assert plan.additional_materials[0].filament.cost_per_kg == 25
        assert plan.additional_materials[1].filament.cost_per_kg == 18

    def test_rechecks_additional_spool(
        self, db_session, make_user, make_printer, catalog
    ):
        user = make_user(superuser=True)
        printer = make_printer(model_name=PROFILE.machine_model)
        build_printer_tool(db_session, printer)
        build_material_slot(db_session, printer, slot_key="A2", spool_id=8)
        catalog, item = _multicolor(catalog)
        options = configuration.profiles(
            db_session, user, catalog, include_printers=True
        )
        config = item["configuration"]
        config["printer_id"] = printer.id
        config["filaments"][1]["supply"] = {
            "feed_id": options.printers[0].feeds[0].id,
            "spool_id": 4,
        }

        with pytest.raises(OperationError, match="slicing_spool_changed"):
            configuration.plan(
                db_session, user, SliceInput.model_validate(item), catalog
            )

    @pytest.mark.parametrize(
        "case",
        [
            {"capabilities": ["multicolor"]},
            {"capabilities": ["color_paint"]},
            {"capabilities": []},
            {"edit": "modifier"},
            {"edit": "overrides"},
            {"edit": "supports"},
            {"multicolor": False},
            {"machine": "Different"},
            {"process": "Fine"},
            {"nozzle_mm": 0.6},
            {"filament_diameter_mm": 2.85},
            {"material": "PETG"},
            {"sha256": "e" * 64},
            {"id": "gone"},
        ],
        ids=[
            "no-paint",
            "no-multi",
            "no-options",
            "no-modifier",
            "no-overrides",
            "no-supports",
            "unsupported-machine",
            "printer",
            "process",
            "nozzle",
            "diameter",
            "material",
            "hash",
            "missing",
        ],
    )
    def test_refuses_unsupported_plate_options(
        self, db_session, make_user, catalog, case
    ):
        change = case.copy()
        capabilities = change.pop("capabilities", None)
        edit = change.pop("edit", None)
        catalog, item = _multicolor(catalog, **change)
        config = item["configuration"]
        if capabilities is not None:
            catalog = provider.Catalog.model_validate(
                {**catalog.model_dump(), "capabilities": capabilities}
            )
        if edit:
            config["settings"]["enable_support"] = True
            config["objects"][0].update(
                {
                    "modifier": {
                        "modifiers": [
                            {
                                "kind": "negative",
                                "x": 1,
                                "y": 2,
                                "z": 3,
                                "height": 2,
                                "depth": 2,
                                "width": 2,
                            }
                        ]
                    },
                    "overrides": {"overrides": {"wall_loops": 6}},
                    "supports": {
                        "supports": [{"first": 0, "last": 0, "mode": "block"}]
                    },
                }[edit]
            )

        with pytest.raises(
            OperationError, match="slicing_(incompatible|profile_changed)"
        ):
            configuration.plan(
                db_session, make_user(), SliceInput.model_validate(item), catalog
            )

    def test_refuses_sibling_height_above_nozzle_limit(
        self, db_session, make_user, catalog
    ):
        data = catalog.model_dump(mode="json")
        data["profiles"][0]["layer_heights_mm"] = [0.2]
        limited = provider.Catalog.model_validate(data)
        item = _request().model_dump(mode="json")
        config = item["configuration"]
        config["other_plates"] = [
            {
                "number": 2,
                "objects": config["objects"],
                "settings": {**config["settings"], "layer_height": 0.28},
            }
        ]

        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session, make_user(), SliceInput.model_validate(item), limited
            )


class TestExpert:
    @pytest.fixture
    def expert_catalog(self, catalog):
        data = catalog.model_dump(mode="json")
        data["profiles"][0].update(
            expert_defaults={
                "initial_layer_print_height": 0.2,
                "initial_layer_acceleration": 1000,
                "fan_min_speed": 20,
                "fan_max_speed": 60,
                "ironing_spacing": 0.1,
            },
            initial_layer_height_range_mm=[0.1, 0.28],
            max_acceleration_mm_s2=9000,
        )
        return provider.Catalog.model_validate(data)

    def test_allows_supported_expert_settings(
        self, db_session, make_user, expert_catalog
    ):
        request = _request().model_dump(mode="json")
        expert = {
            "initial_layer_print_height": 0.24,
            "initial_layer_acceleration": 8000,
            "fan_max_speed": 40,
            "ironing_spacing": 0.15,
        }
        request["configuration"]["settings"]["expert"] = expert

        plan = configuration.plan(
            db_session, make_user(), SliceInput.model_validate(request), expert_catalog
        )

        assert plan.configuration.settings.expert == expert

    @pytest.mark.parametrize(
        "edits",
        [
            {"fan_min_speed": 61},
            {"fan_max_speed": 19},
            {"initial_layer_print_height": 0.32},
            {"initial_layer_print_height": 0.08},
            {"initial_layer_acceleration": 9500},
            {"support_speed": 40},
        ],
        ids=["fan-min", "fan-max", "high", "low", "acceleration", "missing"],
    )
    def test_applies_machine_bounds_to_a_partial_override(
        self, db_session, make_user, expert_catalog, edits
    ):
        request = _request().model_dump(mode="json")
        request["configuration"]["settings"]["expert"] = edits

        with pytest.raises(OperationError, match="slicing_incompatible"):
            configuration.plan(
                db_session,
                make_user(),
                SliceInput.model_validate(request),
                expert_catalog,
            )
