"""Reading the spools a run used from a Moonraker history entry.

Moonraker records them in ``auxiliary_data`` as a ``spool_ids`` field per
provider: a flat list of IDs in the order the active spool changed, with no
tool. The entry is untrusted printer data that only enriches history, so a
malformed field yields nothing rather than failing the run's import.
"""

from __future__ import annotations

import pytest

from app.modules.printing.job_import import reported_spool_ids
from app.modules.printing.print_spools import MAX_SPOOLS


def _field(provider, value, name="spool_ids") -> dict:
    return {"provider": provider, "name": name, "value": value}


class TestReportedSpoolIds:
    def test_reads_each_providers_spools(self):
        entry = {
            "auxiliary_data": [
                _field("spoolman", [12, 15]),
                _field("filaman", [3]),
            ]
        }

        assert reported_spool_ids(entry) == {"spoolman": (12, 15), "filaman": (3,)}

    def test_says_a_run_without_auxiliary_data_reported_nothing(self):
        assert reported_spool_ids({"filename": "Benchy.gcode"}) == {}

    def test_ignores_other_auxiliary_fields(self):
        entry = {"auxiliary_data": [_field("spoolman", 4.2, name="filament_used")]}

        assert reported_spool_ids(entry) == {}

    def test_keeps_the_reported_order_once_per_spool(self):
        entry = {"auxiliary_data": [_field("spoolman", [15, 12, 15])]}

        assert reported_spool_ids(entry) == {"spoolman": (15, 12)}

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param([0, -3], id="non-positive"),
            pytest.param([True, False], id="booleans"),
            pytest.param(["12", 12.0, None, {"id": 12}], id="not-integers"),
        ],
    )
    def test_drops_values_that_are_not_spool_ids(self, value):
        entry = {"auxiliary_data": [_field("spoolman", [*value, 7])]}

        assert reported_spool_ids(entry) == {"spoolman": (7,)}

    @pytest.mark.parametrize(
        "auxiliary",
        [
            pytest.param({"spool_ids": [1]}, id="not-a-list"),
            pytest.param(["spool_ids"], id="field-not-an-object"),
            pytest.param([_field(None, [1])], id="no-provider"),
            pytest.param([_field("   ", [1])], id="blank-provider"),
            pytest.param([_field("p" * 65, [1])], id="provider-too-long"),
            pytest.param([_field("spoolman", 1)], id="value-not-a-list"),
            pytest.param([_field("spoolman", [])], id="empty-list"),
        ],
    )
    def test_skips_a_malformed_field(self, auxiliary):
        assert reported_spool_ids({"auxiliary_data": auxiliary}) == {}

    def test_trims_the_provider_name(self):
        entry = {"auxiliary_data": [_field(" spoolman ", [1])]}

        assert reported_spool_ids(entry) == {"spoolman": (1,)}

    def test_bounds_one_providers_report(self):
        entry = {"auxiliary_data": [_field("spoolman", list(range(1, 200)))]}

        assert reported_spool_ids(entry)["spoolman"] == tuple(range(1, MAX_SPOOLS + 1))
