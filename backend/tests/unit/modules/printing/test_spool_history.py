"""Moonraker spool evidence cannot invent a tool or accept foreign fields."""

from app.modules.printing.spool_history import reported_spools_from_history


class TestReportedSpools:
    def test_reads_supported_history_spool_fields(self):
        reports = reported_spools_from_history(
            [
                {
                    "provider": "filaman",
                    "name": "spool_ids",
                    "value": [56, None, 56, 19, True, -1],
                },
                {"provider": "spoolman", "name": "spool_ids", "value": [22, "9"]},
                {"provider": "custom", "name": "spool_ids", "value": [33]},
                {"provider": "filaman", "name": "spool_ids", "value": {"T0": 71}},
            ]
        )

        assert [
            (spool.provider, spool.spool_id, spool.tool_key) for spool in reports
        ] == [
            ("filaman", 56, None),
            ("filaman", 19, None),
            ("spoolman", 22, None),
        ]
