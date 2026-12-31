"""Bambu MQTT readings must preserve units and distinguish gaps from sparse updates."""

from __future__ import annotations

import pytest

from .conftest import ScriptedMqttClient, make_client

FULL = {"command": "push_status", "gcode_state": "RUNNING", "msg": 0}
DELTA = {"command": "push_status", "msg": 1}
CHAMBER = "temperature_sensor chamber"


def _chamber(serial_prefix: str, report: dict[str, object]) -> object:
    client = make_client(serial=f"{serial_prefix}00A000000001")
    return client._normalize_status({"print": report}).get(CHAMBER)


def _controlled(value: object) -> dict[str, object]:
    """The chamber as machines with chamber control report it."""
    return {"device": {"ctc": {"info": {"temp": value}}}}


class TestNormalizeStatus:
    def test_ignores_speed_command_acknowledgements(self) -> None:
        report = {"print": {"command": "print_speed", "spd_mag": 124}}

        assert "gcode_move" not in make_client()._normalize_status(report)

    def test_leaves_absent_readings_untouched_on_deltas(self) -> None:
        report = {"print": {**DELTA, "gcode_state": "RUNNING"}}

        status = make_client()._normalize_status(report)

        assert status == {"print_stats": {"state": "printing"}}

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param(FULL, id="full"),
            pytest.param(
                {"command": "push_status", "gcode_state": "RUNNING"}, id="legacy"
            ),
        ],
    )
    def test_clears_absent_readings_on_full_status(
        self, fields: dict[str, object]
    ) -> None:
        report = {"print": {**fields, "spd_lvl": 3}}

        status = make_client()._normalize_status(report)

        assert status["gcode_move"] == {"speed_factor": None}
        assert status["print_stats"]["remaining_minutes"] is None

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(None, id="null"),
            pytest.param(False, id="boolean"),
            pytest.param(-1, id="negative"),
            pytest.param(1.5, id="fraction"),
            pytest.param("fast", id="malformed"),
            pytest.param("NaN", id="nonfinite"),
            pytest.param(2**31, id="overflow"),
        ],
    )
    def test_clears_invalid_speed_readings(self, value: object) -> None:
        report = {
            "print": {**DELTA, "spd_mag": value, "spd_lvl": 2, "mc_remaining_time": 7}
        }

        status = make_client()._normalize_status(report)

        assert status["gcode_move"] == {"speed_factor": None}
        assert status["print_stats"]["remaining_minutes"] == 7

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(None, id="null"),
            pytest.param(-1, id="negative"),
            pytest.param(1.5, id="fraction"),
            pytest.param(2**31, id="overflow"),
            pytest.param(True, id="boolean"),
        ],
    )
    def test_clears_invalid_native_minutes(self, value: object) -> None:
        report = {"print": {**DELTA, "mc_remaining_time": value, "spd_mag": 124}}

        status = make_client()._normalize_status(report)

        assert status["print_stats"]["remaining_minutes"] is None
        assert status["gcode_move"] == {"speed_factor": 1.24}

    @pytest.mark.parametrize(
        "prefix",
        [
            pytest.param("039", id="A1"),
            pytest.param("030", id="A1-mini"),
            pytest.param("01P", id="P1S"),
            pytest.param("01S", id="P1P"),
            pytest.param("26A", id="A2L"),
        ],
    )
    def test_a_model_without_a_sensor_reports_no_chamber(self, prefix: str) -> None:
        assert _chamber(prefix, {**DELTA, "chamber_temper": 5}) is None

    def test_reads_the_sensor_of_older_machines(self) -> None:
        assert _chamber("00M", {**DELTA, "chamber_temper": 41.5}) == {
            "temperature": 41.5
        }

    @pytest.mark.parametrize(
        ("value", "temperature"),
        [
            pytest.param(38, 38, id="plain"),
            pytest.param((60 << 16) | 47, 47, id="packed-with-its-target"),
            pytest.param("38", 38, id="text"),
            pytest.param(0, 0, id="freezing"),
            pytest.param(120, 120, id="highest"),
        ],
    )
    def test_reads_the_chamber_of_newer_machines(
        self, value: object, temperature: int
    ) -> None:
        assert _chamber("22E", {**DELTA, **_controlled(value)}) == {
            "temperature": temperature
        }

    def test_prefers_the_newer_reading_when_both_arrive(self) -> None:
        report = {**DELTA, "chamber_temper": 36.0, **_controlled(35)}

        assert _chamber("094", report) == {"temperature": 35}

    @pytest.mark.parametrize(
        "report",
        [
            pytest.param({"chamber_temper": -30.5}, id="too-cold"),
            pytest.param({"chamber_temper": 120.5}, id="too-hot"),
            pytest.param({"chamber_temper": "NaN"}, id="nonfinite"),
            pytest.param(_controlled(121), id="newer-too-hot"),
            pytest.param(_controlled(-1), id="newer-negative"),
            pytest.param(_controlled(None), id="newer-null"),
            pytest.param({"device": {"ctc": []}}, id="newer-malformed"),
            pytest.param({}, id="absent"),
        ],
    )
    def test_drops_an_impossible_chamber_reading(
        self, report: dict[str, object]
    ) -> None:
        assert _chamber("00M", {**DELTA, **report}) is None

    @pytest.mark.parametrize(
        ("report", "reading"),
        [
            pytest.param({"chamber_temper": 41}, None, id="older-field"),
            pytest.param(_controlled(41), {"temperature": 41}, id="newer-field"),
        ],
    )
    def test_an_unlisted_model_reports_only_the_newer_field(
        self, report: dict[str, object], reading: object
    ) -> None:
        assert _chamber("ZZZ", {**DELTA, **report}) == reading


class TestQueryStatus:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "late",
        [
            {**DELTA, "mc_percent": 41},
            {"command": "print_speed", "gcode_state": "IDLE"},
        ],
    )
    async def test_poll_keeps_the_complete_report(
        self, late: dict[str, object]
    ) -> None:
        wire = ScriptedMqttClient(
            messages=[
                {"print": {**FULL, "mc_percent": 40, "spd_mag": 124}},
                {"print": late},
            ]
        )
        client = make_client(mqtt_client_factory=lambda: wire)
        snapshot = await client.query_snapshot()

        assert snapshot.state == "printing"
        assert snapshot.progress == 0.4
        assert snapshot.gcode_move.speed_factor == 1.24

    @pytest.mark.asyncio
    async def test_rejects_fractions_rounded_by_json(self) -> None:
        report = (
            b'{"print":{"gcode_state":"RUNNING","spd_mag":100.00000000000000001,'
            b'"mc_remaining_time":7.00000000000000001}}'
        )
        wire = ScriptedMqttClient(messages=[report])
        client = make_client(mqtt_client_factory=lambda: wire)

        status = (await client.query_status())["result"]["status"]

        assert status["gcode_move"] == {"speed_factor": None}
        assert status["print_stats"]["remaining_minutes"] is None


class TestQuerySnapshot:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("percent", "factor"),
        [
            pytest.param(0, 0.0, id="zero"),
            pytest.param("50", 0.5, id="below-normal"),
            pytest.param(100, 1.0, id="normal"),
            pytest.param(124, 1.24, id="above-normal"),
            pytest.param(166, 1.66, id="fastest-preset"),
        ],
    )
    async def test_reads_speed_override(self, percent: object, factor: float) -> None:
        report = {"print": {**FULL, "spd_lvl": 2, "spd_mag": percent}}
        wire = ScriptedMqttClient(messages=[report])
        client = make_client(mqtt_client_factory=lambda: wire)

        snapshot = await client.query_snapshot()

        assert snapshot.gcode_move.speed_factor == factor
        assert snapshot.gcode_move.extrude_factor is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("minutes", [0, "37"], ids=["zero", "integer-string"])
    async def test_reads_native_minutes(self, minutes: int | str) -> None:
        report = {"print": {**FULL, "mc_remaining_time": minutes}}
        wire = ScriptedMqttClient(messages=[report])
        client = make_client(mqtt_client_factory=lambda: wire)

        snapshot = await client.query_snapshot()

        assert snapshot.print.remaining_minutes == int(minutes)


class TestSubscribeStatus:
    @pytest.mark.asyncio
    async def test_emits_speed_only_deltas(self) -> None:
        wire = ScriptedMqttClient(messages=[{"print": {**DELTA, "spd_mag": 124}}])
        client = make_client(mqtt_client_factory=lambda: wire)
        received: list[dict[str, object]] = []

        async def collect(status: dict[str, object]) -> None:
            received.append(status)

        await client.subscribe_status(collect)

        assert received == [{"gcode_move": {"speed_factor": 1.24}}]
