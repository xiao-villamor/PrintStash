"""Feed identity and position survive the hand-off to a remote Bambu."""

import pytest
from printstash_core.printers import ProviderError
from printstash_core.printers.bambu_feeds import FeedAssignment, ProjectFeeds

from app.modules.printing.connect.commands import feed_mapping


class TestFeedMapping:
    def test_positions_keep_original_feed_indexes(self):
        feeds = ProjectFeeds(
            2,
            3,
            (
                FeedAssignment(2, "ams:1:2", "PLA", "#000000", None),
                FeedAssignment(0, "external", "PETG", "#FFFFFF", None),
            ),
        )
        assert feed_mapping(feeds) == [
            {"slot": 255, "material": "PETG", "color": "#FFFFFF"},
            {"slot": -1, "material": "", "color": ""},
            {"slot": 6, "material": "PLA", "color": "#000000"},
        ]

    @pytest.mark.parametrize("count", (None, 0, 1, 257))
    def test_rejects_unsized_or_out_of_range(self, count):
        feeds = ProjectFeeds(
            1, count, (FeedAssignment(1, "external", "PLA", "#FFFFFF", None),)
        )
        with pytest.raises(ProviderError, match="feed_mapping_unsupported"):
            feed_mapping(feeds)


class TestTelemetry:
    def test_strips_unapproved_capture_fields(self):
        from app.modules.printing.connect.commands import telemetry

        clean = telemetry(
            {
                "print_stats": {
                    "state": "standby",
                    "_capture_available": True,
                    "external_artifact_path": "/private",
                },
                "private": "credential",
                "material_slots": [{"slot_key": "external", "access_code": "secret"}],
            }
        )
        assert clean == {
            "print_stats": {"state": "standby"},
            "material_slots": [{"slot_key": "external"}],
        }

    @pytest.mark.parametrize(
        "data",
        [
            {"print_stats": {"state": "unexpected"}},
            {
                "print_stats": {"state": "printing"},
                "virtual_sdcard": {"progress": float("nan")},
            },
            {"print_stats": {"state": "standby"}, "material_slots": [{}] * 18},
            {"print_stats": {"state": "printing", "filename": {"nested": True}}},
        ],
    )
    def test_malformed_observations_are_rejected(self, data):
        from app.modules.printing.connect.commands import telemetry

        with pytest.raises(ProviderError, match="connect_invalid_response"):
            telemetry(data)
