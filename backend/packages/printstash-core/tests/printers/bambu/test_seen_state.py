"""What a Bambu printer says it is doing, what is wrong and what it is.

Reports carry only what changed, so every reading below arrives in pieces. The
stage matters beyond the screen: once the filament is unloaded at the end of a
print the bed drops, and a photo of the finished piece has to come before.
"""

import pytest

from printstash_core.printers import PrintStage, reported_stage

from .conftest import SERIAL, ScriptedMqttClient, collector, make_client

FINAL = PrintStage.FINAL_FILAMENT_UNLOADING


def _read(*reports):
    client = make_client()
    return [client._normalize_status({"print": report}) for report in reports]


def _stage(*reports):
    return reported_stage(_read(*reports)[-1].get("print_stats", {}))


def _faults(*reports):
    return _read(*reports)[-1]["faults"]["active"]


def _maintenance(*reports):
    return _read(*reports)[-1]["faults"]["maintenance"]


def _units(*reports):
    return _read(*reports)[-1]["material_units"]["units"]


class TestStage:
    @pytest.mark.parametrize(
        ("number", "stage"),
        [
            (1, PrintStage.BED_LEVELING),
            (4, PrintStage.FILAMENT_CHANGE),
            (10, PrintStage.FIRST_LAYER_INSPECTION),
            (22, PrintStage.FILAMENT_UNLOADING),
            ("14", PrintStage.NOZZLE_CLEANING),
        ],
    )
    def test_names_the_step_of_a_running_print(self, number, stage):
        assert _stage({"gcode_state": "RUNNING", "stg_cur": number}) is stage

    @pytest.mark.parametrize(
        ("number", "stage"),
        [
            (5, PrintStage.PAUSED_BY_FILE),
            (6, PrintStage.PAUSED_FILAMENT_RUNOUT),
            (16, PrintStage.PAUSED_BY_USER),
            (17, PrintStage.PAUSED_COVER_OPEN),
            (35, PrintStage.PAUSED_NOZZLE_CLOGGED),
        ],
    )
    def test_names_the_reason_of_a_pause(self, number, stage):
        assert _stage({"stg_cur": number}, {"gcode_state": "PAUSE"}) is stage

    @pytest.mark.parametrize(
        "progress",
        [{"mc_percent": 100}, {"layer_num": 240, "total_layer_num": 240}],
        ids=["percent", "layers"],
    )
    def test_tells_the_last_unloading_from_the_ones_during_a_print(self, progress):
        started = {"gcode_state": "RUNNING", "stg_cur": 0}

        assert _stage(started, progress, {"stg_cur": 22}) is FINAL

    def test_an_unloading_before_the_last_layer_is_an_ordinary_one(self):
        report = {"gcode_state": "RUNNING", "layer_num": 12, "total_layer_num": 240}

        assert _stage(report, {"stg_cur": 22}) is PrintStage.FILAMENT_UNLOADING

    def test_the_progress_of_the_last_print_does_not_end_the_next_one(self):
        assert (
            _stage(
                {"gcode_state": "RUNNING", "mc_percent": 100, "stg_cur": 22},
                {"gcode_state": "FINISH"},
                {"gcode_state": "PREPARE"},
                {"stg_cur": 22},
            )
            is PrintStage.FILAMENT_UNLOADING
        )

    @pytest.mark.parametrize("number", [0, -1, 255, 9999, "soon", None])
    def test_has_no_stage_while_the_printer_names_none_it_knows(self, number):
        status = _read({"gcode_state": "RUNNING", "stg_cur": number})[0]

        assert status["print_stats"]["stage"] is None

    @pytest.mark.parametrize("number", [255, -1, 14])
    def test_the_end_of_a_print_is_told_without_an_unloading(self, number):
        whole = {"gcode_state": "RUNNING", "layer_num": 240, "total_layer_num": 240}
        ending = {"stg_cur": number, "mc_print_sub_stage": 4}

        assert _stage(whole, ending) is PrintStage.FINISHING

    @pytest.mark.parametrize(
        "report",
        [
            {"layer_num": 239, "mc_print_sub_stage": 4},
            {"layer_num": 239, "mc_percent": 100, "mc_print_sub_stage": 4},
            {"layer_num": 240, "mc_print_sub_stage": 3},
            {"layer_num": 240},
            {"layer_num": 240, "mc_print_sub_stage": 4, "gcode_state": "PAUSE"},
            {"layer_num": 240, "mc_print_sub_stage": 4, "gcode_state": "FINISH"},
        ],
        ids=[
            "layers left",
            "only the percentage is complete",
            "another step",
            "no step",
            "paused",
            "over",
        ],
    )
    def test_the_end_of_a_print_needs_every_sign(self, report):
        running = {"gcode_state": "RUNNING", "total_layer_num": 240, "stg_cur": 255}

        assert _stage({**running, **report}) is None

    def test_the_last_unloading_keeps_its_name(self):
        whole = {"gcode_state": "RUNNING", "layer_num": 240, "total_layer_num": 240}

        assert _stage(whole, {"stg_cur": 22, "mc_print_sub_stage": 4}) is FINAL

    def test_the_end_of_one_print_is_not_the_end_of_the_next(self):
        whole = {"gcode_state": "RUNNING", "layer_num": 9, "total_layer_num": 9}

        assert (
            _stage(
                {**whole, "stg_cur": 255, "mc_print_sub_stage": 4},
                {"gcode_state": "FINISH"},
                {"gcode_state": "RUNNING", "stg_cur": 255},
                {"layer_num": 9, "total_layer_num": 9},
            )
            is None
        )

    @pytest.mark.parametrize("state", ["FINISH", "FAILED", "IDLE"])
    def test_forgets_the_stage_when_the_print_is_over(self, state):
        assert (
            _stage({"gcode_state": "RUNNING", "stg_cur": 4}, {"gcode_state": state})
            is None
        )

    def test_a_pause_reason_does_not_outlive_the_pause(self):
        assert (
            _stage({"gcode_state": "PAUSE", "stg_cur": 6}, {"gcode_state": "RUNNING"})
            is None
        )

    def test_says_nothing_for_a_printer_that_never_reports_stages(self):
        assert _read({"gcode_state": "RUNNING"})[0]["print_stats"] == {
            "state": "printing"
        }


class TestFaults:
    def test_reads_every_field_of_a_health_message(self):
        assert _faults({"hms": [{"attr": 0x03000100, "code": 0x00010007}]}) == [
            {
                "code": "0300_0100_0001_0007",
                "severity": "fatal",
                "part": "motion",
                "cause": "bed_temperature_sensor",
            }
        ]

    @pytest.mark.parametrize(
        ("error", "code", "cause"),
        [
            (0x07008011, "0700_8011", "filament_runout"),
            (0x18008006, "1800_8006", "filament_not_fed"),
            (0x07018042, "0701_8042", None),
        ],
    )
    def test_reads_the_error_of_the_print_as_a_code(self, error, code, cause):
        assert _faults({"print_error": error}) == [
            {"code": code, "severity": None, "part": "ams", "cause": cause}
        ]

    @pytest.mark.parametrize(
        ("error", "code", "cause"),
        [
            (0x05008051, "0500_8051", "wrong_build_plate"),
            (0x0500808F, "0500_808F", None),
        ],
    )
    def test_names_a_cause_only_when_its_meaning_is_published(self, error, code, cause):
        assert _faults({"print_error": error}) == [
            {"code": code, "severity": None, "part": "mainboard", "cause": cause}
        ]

    def test_keeps_a_health_message_until_the_printer_withdraws_it(self):
        message = {"hms": [{"attr": 0x07000200, "code": 0x00020003}]}

        assert [
            len(_faults(message, {"print_error": 0})),
            len(_faults(message, {"hms": []})),
        ] == [1, 0]

    @pytest.mark.parametrize(
        "report",
        [
            {"print_error": 0x0300400C, "hms": []},
            {"print_error": 0, "hms": []},
            {"hms": [{"attr": 0x0C000300, "code": 0x0003000B}]},
            {"hms": ["broken", {"attr": "x"}, {}]},
        ],
        ids=["cancelled by a person", "cleared", "routine inspection", "malformed"],
    )
    def test_routine_reports_are_not_faults(self, report):
        assert _faults(report) == []

    @pytest.mark.parametrize(
        ("attribute", "number", "code", "task"),
        [
            (0x05010400, 0x00030001, "0501_0400_0003_0001", "clean_carbon_rods"),
            (0x05010400, 0x00030002, "0501_0400_0003_0002", "lubricate_lead_screws"),
            (0x05010400, 0x00030003, "0501_0400_0003_0003", "lubricate_linear_rods"),
            (0x05010400, 0x00030004, "0501_0400_0003_0004", "lubricate_rails"),
            (0x05010400, 0x00030005, "0501_0400_0003_0005", "clean_hotend_changer"),
            (0x05010400, 0x00030006, "0501_0400_0003_0006", "replace_hotend_latch"),
            (0x05010400, 0x00030007, "0501_0400_0003_0007", "clean_air_filter"),
            (0x05010400, 0x00030010, "0501_0400_0003_0010", "clean_laser"),
            (0x29000000, 0x00030001, "2900_0000_0003_0001", "replace_air_filter"),
        ],
    )
    def test_a_request_for_upkeep_is_maintenance(self, attribute, number, code, task):
        faults = _read({"hms": [{"attr": attribute, "code": number}]})[0]["faults"]

        assert faults == {"active": [], "maintenance": [{"code": code, "task": task}]}

    @pytest.mark.parametrize(
        ("attribute", "number"),
        [
            (0x05010400, 0x00020002),
            (0x05010400, 0x00030099),
            (0x03000100, 0x00030001),
            (0x29000000, 0x00030002),
        ],
        ids=["warning of the group", "unlisted", "another notice", "air quality"],
    )
    def test_a_code_that_does_not_ask_for_upkeep_stays_a_fault(self, attribute, number):
        faults = _read({"hms": [{"attr": attribute, "code": number}]})[0]["faults"]

        assert (len(faults["active"]), faults["maintenance"]) == (1, [])

    def test_a_printer_that_lists_no_faults_is_not_said_to_have_none(self):
        """Only its own list shows that what stopped the last print is gone."""
        [status] = _read({"gcode_state": "FAILED", "print_error": 0})

        assert "faults" not in status

    def test_a_cleared_print_error_is_gone_without_a_list(self):
        assert _faults({"print_error": 0x03008003}, {"print_error": 0}) == []

    def test_a_print_error_never_becomes_maintenance(self):
        faults = _read({"print_error": 0x05010400})[0]["faults"]

        assert (len(faults["active"]), faults["maintenance"]) == (1, [])

    def test_upkeep_is_not_the_reason_of_a_pause(self):
        upkeep = {"attr": 0x05010400, "code": 0x00030002}
        report = {"gcode_state": "PAUSE", "print_error": 0, "hms": [upkeep]}

        assert _read(report)[0]["print_stats"] == {"state": "paused", "message": ""}

    def test_upkeep_does_not_crowd_out_a_fault(self):
        upkeep = [{"attr": 0x05010400, "code": 0x00030000 + n} for n in range(1, 8)]
        broken = [{"attr": 0x07000200, "code": 0x00020000 + n} for n in range(1, 17)]

        faults = _read({"hms": upkeep + broken})[0]["faults"]

        assert (len(faults["active"]), len(faults["maintenance"])) == (16, 7)

    def test_a_full_list_of_faults_does_not_hide_upkeep(self):
        broken = [{"attr": 0x07000200, "code": 0x00020000 + n} for n in range(1, 21)]
        upkeep = {"attr": 0x05010400, "code": 0x00030002}

        assert len(_maintenance({"hms": [*broken, upkeep]})) == 1

    def test_a_repeated_request_is_listed_once(self):
        upkeep = {"attr": 0x05010400, "code": 0x00030002}

        assert len(_maintenance({"hms": [upkeep, upkeep]})) == 1

    def test_keeps_maintenance_until_the_printer_withdraws_it(self):
        message = {"hms": [{"attr": 0x05010400, "code": 0x00030002}]}

        assert [
            len(_maintenance(message, {"print_error": 0})),
            len(_maintenance(message, {"hms": []})),
        ] == [1, 0]

    def test_says_nothing_when_the_report_does_not_speak_of_faults(self):
        assert "faults" not in _read({"mc_percent": 4})[0]


class TestAms:
    def test_reads_the_condition_of_a_unit(self):
        unit = {
            "id": "1",
            "info": "1003",
            "humidity": "4",
            "humidity_raw": "31",
            "temp": "24.5",
            "dry_time": 95,
            "tray": [],
        }

        assert _units({"ams": {"ams": [unit]}}) == [
            {
                "unit": "1",
                "name": "B",
                "model": "ams_2_pro",
                "humidity_percent": 31,
                "dryness": 4,
                "temperature": 24.5,
                "drying_minutes": 95,
            }
        ]

    @pytest.mark.parametrize(
        ("unit", "tray", "name"),
        [
            ("0", "0", "A1"),
            ("3", "3", "D4"),
            ("128", "0", "HT-A"),
            ("135", "0", "HT-H"),
            ("16", "0", "16-0"),
        ],
    )
    def test_names_a_tray_as_the_printer_does(self, unit, tray, name):
        report = {"ams": {"ams": [{"id": unit, "tray": [{"id": tray}]}]}}

        assert _read(report)[0]["material_slots"][0]["label"] == name

    @pytest.mark.parametrize(
        ("unit", "info", "model", "name"),
        [
            ("16", "5", "ams_lite_a2", "AMS lite"),
            ("32", "6", "ams_3h", "AMS 3H"),
            ("33", "7", "ams_3p", "AMS 3P"),
        ],
    )
    def test_names_a_unit_without_a_letter_by_its_model(self, unit, info, model, name):
        trays = [{"id": "0"}, {"id": "3"}]
        status = _read({"ams": {"ams": [{"id": unit, "info": info, "tray": trays}]}})[0]

        [read] = status["material_units"]["units"]
        labels = [slot["label"] for slot in status["material_slots"]]
        assert (read["model"], read["name"], labels) == (
            model,
            name,
            [f"{name}-1", f"{name}-4"],
        )

    def test_numbers_two_units_of_one_model_without_a_letter(self):
        units = [{"id": n, "info": "5", "tray": [{"id": "0"}]} for n in ("17", "16")]
        status = _read({"ams": {"ams": units}})[0]

        names = {u["unit"]: u["name"] for u in status["material_units"]["units"]}
        labels = {s["slot_key"]: s["label"] for s in status["material_slots"]}
        assert (names, labels) == (
            {"16": "AMS lite 1", "17": "AMS lite 2"},
            {"ams:16:0": "AMS lite 1-1", "ams:17:0": "AMS lite 2-1"},
        )

    @pytest.mark.parametrize("info", [None, "9"], ids=["not reported", "unknown"])
    def test_a_unit_of_an_unknown_model_keeps_its_number(self, info):
        report = {"id": "16", "info": info, "tray": [{"id": "0"}]}
        status = _read({"ams": {"ams": [report]}})[0]

        assert status["material_units"]["units"][0]["name"] == "16"
        assert status["material_slots"][0]["label"] == "16-0"

    @pytest.mark.parametrize(
        ("unit", "info", "name"), [("0", "2", "A"), ("128", "4", "HT-A")]
    )
    def test_a_unit_with_a_letter_keeps_it_whatever_its_model(self, unit, info, name):
        assert _units({"ams": {"ams": [{"id": unit, "info": info}]}})[0]["name"] == name

    def test_a_later_partial_report_keeps_the_name_of_the_model(self):
        first = {"ams": {"ams": [{"id": "16", "info": "5"}]}}
        tray = {"ams": {"ams": [{"id": "16", "tray": [{"id": "1"}]}]}}

        assert _read(first, tray)[-1]["material_slots"][0]["label"] == "AMS lite-2"

    def test_a_partial_report_keeps_what_it_does_not_repeat(self):
        first = {"ams": {"ams": [{"id": "0", "humidity_raw": "31", "temp": "24"}]}}

        unit = _units(first, {"ams": {"ams": [{"id": "0", "temp": "25"}]}})[0]

        assert (unit["humidity_percent"], unit["temperature"]) == (31, 25)

    def test_a_complete_report_drops_a_unit_that_was_unplugged(self):
        both = {"ams": {"ams": [{"id": "0"}, {"id": "1"}]}}
        one = {
            "command": "push_status",
            "gcode_state": "IDLE",
            "ams": {"ams": [{"id": "0"}]},
        }

        assert [unit["name"] for unit in _units(both, one)] == ["A"]

    @pytest.mark.parametrize(
        ("field", "value"),
        [("humidity", "0"), ("humidity_raw", "0"), ("temp", "0.0"), ("info", "zz")],
    )
    def test_a_reading_the_unit_does_not_have_stays_unknown(self, field, value):
        unit = _units({"ams": {"ams": [{"id": "0", field: value}]}})[0]

        assert {
            value for key, value in unit.items() if key not in ("unit", "name")
        } == {None}


class TestDevice:
    @pytest.mark.parametrize(
        ("functions", "mode"),
        [("3EC1AFFF9CFF", "off"), ("41AFFF9CFF", "off"), ("1", "on")],
    )
    def test_reads_whether_commands_need_a_signature(self, functions, mode):
        assert _read({"fun": functions})[0]["device"] == {"developer_mode": mode}

    def test_reads_both_lights_of_a_printer_that_has_two(self):
        lights = [
            {"node": "chamber_light", "mode": "on"},
            {"node": "chamber_light2", "mode": "off"},
        ]
        assert _read({"lights_report": lights})[0]["device"] == {
            "lights": [
                {"light": "chamber", "on": True},
                {"light": "chamber_2", "on": False},
            ]
        }

    @pytest.mark.parametrize(("mode", "on"), [("on", True), ("off", False)])
    def test_reads_the_chamber_light(self, mode, on):
        lights = [
            {"node": "work_light", "mode": "flashing"},
            {"node": "chamber_light", "mode": mode},
        ]
        assert _read({"lights_report": lights})[0]["device"] == {
            "lights": [{"light": "chamber", "on": on}]
        }

    @pytest.mark.parametrize(
        ("level", "profile"),
        [(1, "silent"), (2, "standard"), (3, "sport"), (4, "ludicrous")],
    )
    def test_reads_the_speed(self, level, profile):
        assert _read({"spd_lvl": level})[0]["device"] == {"speed_profile": profile}

    def test_reads_the_strength_of_the_wireless_signal(self):
        assert _read({"wifi_signal": "-52dBm"})[0]["device"] == {"wifi_dbm": -52}

    @pytest.mark.parametrize(
        "report",
        [
            {"wifi_signal": "strong"},
            {"fun": "zz"},
            {"fun": None},
            {"spd_lvl": 0},
            {"spd_lvl": 5},
            {"lights_report": None},
            {"lights_report": [{"node": "work_light", "mode": "on"}]},
            {"lights_report": [{"node": "chamber_light", "mode": "flashing"}]},
            {},
        ],
    )
    def test_says_nothing_about_what_it_cannot_read(self, report):
        assert "device" not in _read(report)[0]

    @pytest.mark.asyncio
    async def test_reads_the_firmware_from_the_answer_to_the_version_request(self):
        version = {"name": "ota", "sw_ver": "01.09.01.00", "sn": SERIAL}
        seen = []
        wire = ScriptedMqttClient(
            messages=[
                {"info": {"command": "get_version", "module": [version]}},
                {"print": {"gcode_state": "IDLE"}},
            ]
        )

        await make_client(mqtt_client_factory=lambda: wire).subscribe_status(
            collector(seen)
        )

        assert seen[0] == {"device": {"firmware": "01.09.01.00"}}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["10.10.10.10", "192.0.2.10", "newest", None])
    async def test_a_version_that_is_not_one_is_not_shown(self, version):
        seen = []
        module = {"name": "ota", "sw_ver": version}
        wire = ScriptedMqttClient(
            messages=[
                {"info": {"module": [module]}},
                {"print": {"gcode_state": "IDLE"}},
            ]
        )

        await make_client(mqtt_client_factory=lambda: wire).subscribe_status(
            collector(seen)
        )

        assert [status for status in seen if "device" in status] == []


class TestMessages:
    @pytest.mark.asyncio
    async def test_an_observer_sees_every_message_as_it_came(self):
        report = {"print": {"gcode_state": "IDLE"}}
        answer = {"info": {"command": "get_version"}}
        wire = ScriptedMqttClient(messages=[answer, b"not json", report])
        client = make_client(mqtt_client_factory=lambda: wire)
        seen = []
        client.observe_messages(seen.append)

        await client.subscribe_status(collector([]))

        assert seen == [answer, report]
