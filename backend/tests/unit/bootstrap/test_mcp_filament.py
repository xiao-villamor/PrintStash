"""When a filament counts as low, enough or unknown.

Someone buys filament from this answer. An amount nobody recorded must never read as
empty or full, and a low spool with a full spare must not look like a purchase.
"""

import pytest

from app.api.v1.spoolman import SpoolRead
from app.bootstrap.mcp_filament import (
    filament_stock,
    loaded_filament,
    remaining_percent,
    stock_level,
)
from app.schemas.fleet import (
    FleetLoadedSlot,
    FleetPrinterBoardRead,
    FleetSpoolLevel,
    FleetSpoolLevels,
    FleetSummary,
)


def _spool(number: int, left: float | None, filament: int | None = 10, **extra):
    used = None if left is None else 1000.0 - left
    return SpoolRead(
        id=number, filament_id=filament, remaining_weight=left, used_weight=used
    ).model_copy(update=extra)


def _loaded(remain: float | None, left: float | None) -> dict[str, object]:
    slot = FleetLoadedSlot(
        slot_key="a",
        label="A",
        material_type="PLA",
        material_brand=None,
        spool_filament_id=10,
        color_hex=None,
        spool_id=1,
        remain_percent=remain,
    )
    summary = FleetSummary(
        total_printers=1,
        queued_jobs=0,
        active_jobs=0,
        draining_printers=0,
        maintenance_printers=0,
        attention_jobs=0,
        printers=[
            FleetPrinterBoardRead(
                printer_id=7, name="P", status="ready", loaded_material_slots=[slot]
            )
        ],
    )
    level = FleetSpoolLevel(
        printer_id=7,
        slot_key="a",
        spool_id=1,
        remaining_weight=left,
        used_weight=None if left is None else 1000 - left,
    )
    [row] = loaded_filament(
        summary,
        FleetSpoolLevels(status="available", read_at=None, levels=[level]),
        15,
    )
    return row


class TestRemainingPercent:
    @pytest.mark.parametrize(
        ("remaining", "used", "expected"),
        [
            pytest.param(150, 850, 15, id="share"),
            pytest.param(0, 1000, 0, id="empty"),
            pytest.param(-5, 1005, 0, id="overdrawn"),
            pytest.param(500, -20, 100, id="negative-use"),
            pytest.param(None, 10, None, id="no-remaining"),
            pytest.param(10, None, None, id="no-used"),
        ],
    )
    def test_matches_the_share_the_app_shows(self, remaining, used, expected):
        assert remaining_percent(remaining, used) == expected


class TestStockLevel:
    @pytest.mark.parametrize(
        ("percent", "expected"),
        [(15, "low"), (15.1, "ok"), (0, "low"), (None, "unknown")],
    )
    def test_is_low_up_to_the_threshold(self, percent, expected):
        assert stock_level(percent, 15) == expected


class TestLoadedFilament:
    @pytest.mark.parametrize(
        ("remain", "left", "level", "source"),
        [
            pytest.param(90, 100, "low", "spoolman", id="inventory-first"),
            pytest.param(90, None, "ok", "printer", id="printer-report"),
            pytest.param(None, None, "unknown", None, id="neither"),
        ],
    )
    def test_names_where_the_amount_comes_from(self, remain, left, level, source):
        row = _loaded(remain, left)

        assert (row["level"], row["percent_source"]) == (level, source)


class TestFilamentStock:
    @pytest.mark.parametrize(
        ("weights", "threshold", "expected"),
        [
            pytest.param([100, 900], None, "ok", id="full-spare"),
            pytest.param([100, 150], None, "low", id="every-spool-low"),
            pytest.param([100, None], None, "unknown", id="unweighed-spare"),
            pytest.param([900, None], None, "ok", id="enough-despite-unweighed"),
            pytest.param([100, 150], 250, "ok", id="at-reorder-point"),
            pytest.param([100, 149], 250, "low", id="under-reorder-point"),
            pytest.param([100, None], 250, "unknown", id="under-but-unweighed"),
            pytest.param([-50, 250], 250, "ok", id="overdrawn-counts-as-empty"),
        ],
    )
    def test_judges_all_spools_of_a_filament_together(
        self, weights, threshold, expected
    ):
        spools = [_spool(index + 1, left) for index, left in enumerate(weights)]

        [row] = filament_stock(spools, threshold)

        assert row["level"] == expected

    def test_keeps_spools_without_a_filament_apart(self):
        rows = filament_stock([_spool(1, 100, None), _spool(2, 900, None)], None)

        assert [row["level"] for row in rows] == ["low", "ok"]

    def test_reports_no_total_when_nothing_was_weighed(self):
        [row] = filament_stock([_spool(1, None)], None)

        assert (row["remaining_g"], row["spools_without_weight"]) == (None, 1)

    def test_orders_ties_by_spool(self):
        rows = filament_stock([_spool(9, 100, 1), _spool(3, 100, 2)], None)

        assert [row["filament_id"] for row in rows] == [2, 1]

    def test_an_empty_inventory_has_no_rows(self):
        assert filament_stock([], None) == []

    def test_overdrawn_spool_cannot_reduce_the_spare(self):
        [row] = filament_stock([_spool(1, -50), _spool(2, 250)], 250)

        assert (row["remaining_g"], row["level"]) == (250, "ok")
