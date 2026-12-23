"""A start uses a new snapshot from its own connection and is never replayed."""

import json

import pytest

from printstash_core.printers.bambu_feeds import FeedAssignment, ProjectFeeds
from printstash_core.printers.models import ProviderError

from .conftest import ScriptedMqttClient, make_client


class StartSession(ScriptedMqttClient):
    def __init__(self, state: str, *, drop: bool = False, report=None):
        super().__init__()
        self.state = state
        self.drop = drop
        self.report = report or {}

    def publish(self, topic, payload, *, qos, retain):
        info = super().publish(topic, payload, qos=qos, retain=retain)
        request = json.loads(payload)
        if "pushing" in request:
            self._deliver(
                {
                    "print": {
                        "command": "push_status",
                        "msg": 0,
                        "gcode_state": self.state,
                        **self.report,
                    }
                }
            )
        elif self.drop:
            if self.on_disconnect:
                self.on_disconnect(self, None, None, 1)
        else:
            self._deliver({"print": {**request["print"], "result": "success"}})
        return info


def _assignment():
    return ProjectFeeds(
        used_filament_count=2,
        project_filament_count=3,
        assignments=(
            FeedAssignment(0, "ams:0:1", "PLA", "#112233", "old-spool"),
            FeedAssignment(2, "external", "PETG", "#445566", None),
        ),
    )


def _full_report(info=1):
    return {
        "ams": {
            "ams": [
                {
                    "id": "0",
                    "info": info,
                    "tray": [
                        {
                            "id": "1",
                            "tray_type": "PLA",
                            "tray_color": "112233FF",
                            "tray_uuid": "new-spool",
                        }
                    ],
                }
            ]
        },
        "vt_tray": {"tray_type": "PETG", "tray_color": "445566FF"},
    }


class TestStart:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("filename", ["cube.gcode", "cube.3mf"])
    @pytest.mark.parametrize(
        ("state", "code"),
        [
            ("RUNNING", "printer_busy"),
            ("SLICING", "printer_busy"),
            ("PREPARE", "printer_busy"),
            ("PAUSE", "printer_busy"),
            ("INIT", "printer_not_ready"),
            ("", "printer_not_ready"),
        ],
    )
    async def test_busy_report_refuses_start_in_the_same_session(
        self, filename, state, code
    ):
        wire = StartSession(state)
        client = make_client(mqtt_client_factory=lambda: wire)
        with pytest.raises(ProviderError, match=code):
            if filename.endswith(".3mf"):
                await client.start_project(filename, 2, "1742")
            else:
                await client.start(filename)
        published = [call[2] for call in wire.calls if call[0] == "publish"]
        assert [payload["pushing"]["command"] for payload in published] == ["pushall"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("filename", ["cube.gcode", "cube.3mf"])
    async def test_refused_publication_gate_sends_only_the_idle_probe(self, filename):
        wire = StartSession("IDLE")
        client = make_client(mqtt_client_factory=lambda: wire)

        def fence():
            assert any(call[0] == "publish" for call in wire.calls)
            raise ProviderError(
                "stock_observation_stale", code="stock_observation_stale"
            )

        with pytest.raises(ProviderError, match="stock_observation_stale"):
            if filename.endswith(".3mf"):
                await client.start_project(filename, 2, "1742", before_publish=fence)
            else:
                await client.start(filename, before_publish=fence)
        published = [call[2] for call in wire.calls if call[0] == "publish"]
        assert [payload["pushing"]["command"] for payload in published] == ["pushall"]

    @pytest.mark.asyncio
    async def test_disconnect_before_ack_publishes_start_once(self):
        wire = StartSession("IDLE", drop=True)
        client = make_client(mqtt_client_factory=lambda: wire)
        with pytest.raises(ProviderError, match="dispatch_outcome_unknown"):
            await client.start_project("cube.3mf", 2, "1742")
        starts = [
            call[2]["print"]
            for call in wire.calls
            if call[0] == "publish" and "print" in call[2]
        ]
        assert len(starts) == 1
        assert (
            starts[0]["task_id"]
            == starts[0]["project_id"]
            == starts[0]["subtask_id"]
            == "1742"
        )


class TestStartProject:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("prefix", "kind"),
        [("039", 2), ("030", 2), ("01S", 1), ("01P", 1), ("00M", 1), ("03W", 1)],
        ids=["A1", "A1-mini", "P1P", "P1S", "X1C", "X1E"],
    )
    async def test_selected_project_feeds_encode_for_supported_families(
        self, prefix, kind
    ):
        wire = StartSession("IDLE", report=_full_report(kind))
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = f"{prefix}00A000000000"
        receipt = await client.start_project("cube.3mf", 2, "1742", feeds=_assignment())
        start = [
            call[2]["print"]
            for call in wire.calls
            if call[0] == "publish" and "print" in call[2]
        ][0]
        assert start["ams_mapping"] == [1, -1, -1]
        assert start["ams_mapping2"] == [
            {"ams_id": 0, "slot_id": 1},
            {"ams_id": 255, "slot_id": 255},
            {"ams_id": 255, "slot_id": 0},
        ]
        assert start["use_ams"] is True
        assert receipt["replaced_trays"] == {"ams:0:1": "new-spool"}

    @pytest.mark.asyncio
    async def test_two_units_pad_the_legacy_mapping_to_eight_elements(self):
        report = _full_report()
        report["ams"]["ams"].append({"id": "1", "info": 1, "tray": []})
        wire = StartSession("IDLE", report=report)
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = "01P00A000000000"
        await client.start_project("cube.3mf", 2, "1742", feeds=_assignment())
        start = [
            call[2]["print"]
            for call in wire.calls
            if call[0] == "publish" and "print" in call[2]
        ][0]
        assert start["ams_mapping"] == [1, -1, -1, -1, -1, -1, -1, -1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("serial", "info"),
        [
            ("094", 1),
            ("20P", 1),
            ("26A", 2),
            ("01P", 3),
            ("01P", 4),
            ("01P", 5),
            ("01P", 6),
        ],
    )
    async def test_refuses_other_printers_or_ams_encodings(self, serial, info):
        wire = StartSession("IDLE", report=_full_report(info))
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = f"{serial}00A000000000"
        with pytest.raises(ProviderError, match="feed_mapping_unsupported"):
            await client.start_project("cube.3mf", 2, "1742", feeds=_assignment())

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("unit_tray", "reason"),
        [
            (None, "feed_unit_missing"),
            ({"id": "1", "tray_type": ""}, "feed_slot_empty"),
            ({"id": "1", "state": 9}, "feed_state_unknown"),
            ({"id": "1", "tray_type": "PETG"}, "feed_material_changed"),
            (
                {"id": "1", "tray_type": "PLA", "tray_color": "FFFFFF"},
                "feed_color_changed",
            ),
        ],
    )
    async def test_incomplete_or_changed_fresh_tray_never_starts(
        self, unit_tray, reason
    ):
        report = _full_report()
        if unit_tray is None:
            report["ams"]["ams"].clear()
        else:
            report["ams"]["ams"][0]["tray"][0] = unit_tray
        wire = StartSession("IDLE", report=report)
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = "01P00A000000000"
        with pytest.raises(ProviderError, match=reason):
            await client.start_project("cube.3mf", 2, "1742", feeds=_assignment())
        assert len([call for call in wire.calls if call[0] == "publish"]) == 1

    @pytest.mark.asyncio
    async def test_records_fresh_spool_evidence_before_a_lost_ack(self):
        wire = StartSession("IDLE", drop=True, report=_full_report())
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = "01P00A000000000"
        evidence = []
        with pytest.raises(ProviderError, match="dispatch_outcome_unknown"):
            await client.start_project(
                "cube.3mf", 2, "1742", feeds=_assignment(), on_validated=evidence.append
            )
        assert evidence == [
            {"replaced_trays": {"ams:0:1": "new-spool"}, "rfid_start": {}}
        ]

    @pytest.mark.asyncio
    async def test_external_only_mapping_disables_ams(self):
        wire = StartSession("IDLE", report=_full_report())
        client = make_client(mqtt_client_factory=lambda: wire)
        client.serial = "01P00A000000000"
        feeds = ProjectFeeds(
            1, 3, (FeedAssignment(2, "external", "PETG", "#445566", None),)
        )
        await client.start_project("cube.3mf", 2, "1742", feeds=feeds)
        payload = [
            call[2]["print"]
            for call in wire.calls
            if call[0] == "publish" and "print" in call[2]
        ][0]
        assert payload["ams_mapping"] == [-1, -1, -1]
        assert payload["ams_mapping2"][2] == {"ams_id": 255, "slot_id": 0}
        assert payload["use_ams"] is False
