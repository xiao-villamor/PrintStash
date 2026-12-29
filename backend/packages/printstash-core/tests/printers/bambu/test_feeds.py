"""Encode a Bambu feed mapping only from a fresh report that still matches the plan."""

from typing import Any

import pytest

from printstash_core.printers.bambu_feeds import (
    FeedAssignment,
    ProjectFeeds,
    active_feed,
    assignable_tray,
    feed_address,
    hex_bits,
    project_feed_payload,
    tray_state,
)
from printstash_core.printers.models import ProviderError

SERIAL = "01S00C123456789"
PLA = FeedAssignment(0, "ams:0:1", "PLA", "#112233", None)
STANDARD = {"id": "0", "info": "1"}
HT = {"id": "128", "info": "4"}
HT_TRAY = FeedAssignment(0, "ams:128:0", "PLA", "#112233", None)


def _report(*units: dict[str, Any]) -> dict[str, Any]:
    return {"ams": {"ams": list(units)}}


def _slot(**overrides: Any) -> dict[str, Any]:
    return {
        "state": "loaded",
        "material_type": "PLA",
        "color_hex": "#112233",
        "tray_uuid": None,
        **overrides,
    }


def _payload(
    feeds: ProjectFeeds,
    *,
    report: dict[str, Any] | None = None,
    slots: dict[str, dict[str, Any]] | None = None,
    serial: str = SERIAL,
) -> tuple[dict[str, Any], dict[str, str]]:
    return project_feed_payload(
        serial,
        _report({"id": "0", "info": "1"}) if report is None else report,
        feeds,
        {"ams:0:1": _slot()} if slots is None else slots,
    )


def _refusal(feeds: ProjectFeeds, **options: Any) -> str:
    with pytest.raises(ProviderError) as refused:
        _payload(feeds, **options)
    return str(refused.value.code)


class TestFeedAddress:
    def test_rejects_an_address_outside_the_ams_grid(self) -> None:
        with pytest.raises(ProviderError) as refused:
            feed_address("ams:4:0")
        assert refused.value.code == "feed_mapping_unsupported"


class TestAssignableTray:
    @pytest.mark.parametrize(
        ("key", "assignable"),
        [
            ("ams:0:0", True),
            ("ams:3:3", True),
            ("ams:4:0", False),
            ("ams:128:0", False),
            ("external", False),
        ],
    )
    def test_accepts_only_the_trays_of_the_four_usual_units(
        self, key: str, assignable: bool
    ) -> None:
        assert assignable_tray(key) is assignable


class TestHexBits:
    @pytest.mark.parametrize(
        ("value", "bits"),
        [("0x1f", 31), ("ff", 255), (6, 6), ("zz", None), (True, None), (1.5, None)],
    )
    def test_reads_only_hex_strings_or_plain_integers(
        self, value: object, bits: int | None
    ) -> None:
        assert hex_bits(value) == bits


class TestTrayState:
    def test_trusts_a_reported_physical_presence(self) -> None:
        tray = tray_state({"tray_type": ""}, physically_present=True)
        assert tray["state"] == "unknown"


class TestUnmappedProject:
    @pytest.mark.parametrize(
        ("used", "report", "payload"),
        [
            (1, {}, {"ams_mapping2": []}),
            (None, _report(), {"ams_mapping2": [], "use_ams": False}),
        ],
        ids=["single-filament", "no-ams-units"],
    )
    def test_sends_an_empty_mapping_without_assignments(
        self, used: int | None, report: dict[str, Any], payload: dict[str, Any]
    ) -> None:
        feeds = ProjectFeeds(used_filament_count=used, project_filament_count=1)
        assert _payload(feeds, report=report, slots={}) == (payload, {})

    @pytest.mark.parametrize(
        ("used", "code"),
        [(None, "feed_state_unknown"), (2, "feed_assignment_required")],
        ids=["unknown-count", "multi-filament"],
    )
    def test_requires_assignments_for_ams_projects(
        self, used: int | None, code: str
    ) -> None:
        feeds = ProjectFeeds(used_filament_count=used, project_filament_count=2)
        assert _refusal(feeds) == code

    def test_refuses_a_report_without_ams_state(self) -> None:
        feeds = ProjectFeeds(None, 1, (PLA,))
        assert _refusal(feeds, report={}) == "feed_state_unknown"


class TestAssignmentChecks:
    @pytest.mark.parametrize(
        "count", [None, 0, 257], ids=["unknown", "zero", "too-many"]
    )
    def test_refuses_an_unusable_project_filament_count(
        self, count: int | None
    ) -> None:
        assert _refusal(ProjectFeeds(1, count, (PLA,))) == "feed_state_unknown"

    @pytest.mark.parametrize(
        "assignments",
        [(PLA, PLA), (FeedAssignment(3, "ams:0:1", "PLA", "#112233", None),)],
        ids=["duplicate-index", "index-outside-project"],
    )
    def test_refuses_an_assignment_outside_the_project(
        self, assignments: tuple[FeedAssignment, ...]
    ) -> None:
        assert _refusal(ProjectFeeds(1, 3, assignments)) == "feed_state_unknown"

    def test_refuses_a_slot_without_a_known_color(self) -> None:
        slots = {"ams:0:1": _slot(color_hex=None)}
        assert _refusal(ProjectFeeds(1, 1, (PLA,)), slots=slots) == "feed_state_unknown"

    def test_maps_a_matching_slot_in_both_generations(self) -> None:
        payload, replaced = _payload(ProjectFeeds(1, 1, (PLA,)))
        assert payload == {
            "ams_mapping": [1],
            "ams_mapping2": [{"ams_id": 0, "slot_id": 1}],
            "use_ams": True,
        }
        assert replaced == {}

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param(HT, id="ams-ht"),
            pytest.param({"id": "16", "info": "5"}, id="unit-16"),
            pytest.param({"id": "32", "info": "7"}, id="unit-32"),
        ],
    )
    def test_maps_normal_trays_beside_a_unit_it_cannot_assign(
        self, other: dict[str, Any]
    ) -> None:
        second = FeedAssignment(1, "ams:0:3", "PLA", "#112233", None)
        payload, _ = _payload(
            ProjectFeeds(2, 2, (PLA, second)),
            report=_report(STANDARD, other),
            slots={"ams:0:1": _slot(), "ams:0:3": _slot(), "ams:128:0": _slot()},
        )
        assert payload == {
            "ams_mapping": [1, 3],
            "ams_mapping2": [
                {"ams_id": 0, "slot_id": 1},
                {"ams_id": 0, "slot_id": 3},
            ],
            "use_ams": True,
        }

    def test_pads_the_older_mapping_for_two_normal_units(self) -> None:
        report = _report(STANDARD, {"id": "1", "info": "1"}, HT)
        payload, _ = _payload(ProjectFeeds(1, 1, (PLA,)), report=report)
        assert payload["ams_mapping"] == [1, -1, -1, -1, -1, -1, -1, -1]

    def test_refuses_the_tray_of_an_ams_ht(self) -> None:
        code = _refusal(
            ProjectFeeds(1, 1, (HT_TRAY,)),
            report=_report(STANDARD, HT),
            slots={"ams:0:1": _slot(), "ams:128:0": _slot()},
        )
        assert code == "feed_mapping_unsupported"

    def test_refuses_a_normal_unit_of_an_unknown_kind(self) -> None:
        report = _report({"id": "0", "info": "9"}, HT)
        assert _refusal(ProjectFeeds(1, 1, (PLA,)), report=report) == (
            "feed_mapping_unsupported"
        )

    @pytest.mark.parametrize(
        "assignments",
        [
            (),
            tuple(
                FeedAssignment(index, "external", "PLA", "#112233", None)
                for index in range(2)
            ),
        ],
        ids=["unassigned", "external-spool"],
    )
    def test_refuses_several_filaments_when_only_an_ams_ht_is_connected(
        self, assignments: tuple[FeedAssignment, ...]
    ) -> None:
        code = _refusal(
            ProjectFeeds(2, 2, assignments),
            report=_report(HT),
            slots={"ams:128:0": _slot(), "external": _slot()},
        )
        assert code == "feed_mapping_unsupported"

    def test_leaves_one_filament_to_the_printer_with_only_an_ams_ht(self) -> None:
        payload = _payload(
            ProjectFeeds(1, 1), report=_report(HT), slots={"ams:128:0": _slot()}
        )
        assert payload == ({"ams_mapping2": [], "use_ams": True}, {})


class TestActiveFeed:
    @pytest.mark.parametrize(
        ("tray_now", "feed"),
        [
            ("0", "ams:0:0"),
            ("3", "ams:0:3"),
            ("6", "ams:1:2"),
            (15, "ams:3:3"),
            ("254", "external"),
        ],
    )
    def test_names_the_feed_the_printer_draws_from(
        self, tray_now: object, feed: str
    ) -> None:
        assert active_feed({"ams": {"tray_now": tray_now}}) == feed

    @pytest.mark.parametrize(
        "report",
        [
            {},
            {"ams": None},
            {"ams": {}},
            {"ams": {"tray_now": "255"}},
            {"ams": {"tray_now": "16"}},
            {"ams": {"tray_now": "128"}},
            {"ams": {"tray_now": "-1"}},
            {"ams": {"tray_now": "none"}},
        ],
    )
    def test_names_no_feed_it_cannot_place(self, report: dict[str, Any]) -> None:
        assert active_feed(report) is None
