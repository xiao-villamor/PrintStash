"""Nothing that identifies a printer or opens it leaves in a message.

The boundary is an allowlist: a field leaves when its shape names it and its
value fits. Printers add fields with every firmware, so an unknown one stays
behind. A second check refuses a permitted value that repeats a secret of the
printer. Every serial, address and code here is made up.
"""

import json

import pytest

from printstash_core.printers.message_shapes import BAMBU_MESSAGE, STATUS
from printstash_core.printers.redaction import (
    Every,
    Flag,
    Number,
    OneOf,
    Reads,
    Record,
    Secrets,
    redact,
)

SERIAL = "01P00A000000001"
ADDRESS = "192.0.2.10"
ACCESS_CODE = "31415926"
SECRETS = Secrets((SERIAL, ADDRESS, ACCESS_CODE))

COPIES = {
    "serial": SERIAL,
    "serial in lower case": SERIAL.lower(),
    "address": ADDRESS,
    "address as a number": 3221225994,
    "address as a reversed number": 167903424,
    "access code": ACCESS_CODE,
    "access code as a number": int(ACCESS_CODE),
    "in a sentence": f"printer {SERIAL} at {ADDRESS} refused {ACCESS_CODE}",
    "in a url": f"rtsps://bblp:{ACCESS_CODE}@{ADDRESS}:322/streaming/live/1",
    "in an error": f"ConnectionRefusedError: [Errno 111] ({ADDRESS!r}, 8883)",
    "in a list": [1, [SERIAL, {"code": ACCESS_CODE}], ADDRESS],
    "in an object": {"net": {"info": [{"ip": ADDRESS, "sn": SERIAL}]}},
    "as a name": {SERIAL: {ADDRESS: ACCESS_CODE}},
}


def _leaks(value):
    text = json.dumps(value).casefold()
    return [
        secret
        for secret in (SERIAL.casefold(), ADDRESS, ACCESS_CODE, "3221225994")
        if secret in text
    ]


def _paths(shape, path=()):
    """Every place a shape gives a name to, as the keys that lead there."""
    if isinstance(shape, Record):
        for name, inner in shape.fields.items():
            yield (*path, name)
            yield from _paths(inner, (*path, name))
    elif isinstance(shape, Every):
        yield from _paths(shape.item, (*path, 0))


def _planted(path, value):
    for step in reversed(path):
        value = [value] if step == 0 else {step: value}
    return value


class TestRules:
    def test_a_named_field_leaves_with_its_value(self):
        shape = Record({"percent": Number(0, 100), "on": Flag(), "state": OneOf("RUN")})

        found = redact(shape, {"percent": 41, "on": True, "state": "RUN"}, SECRETS)

        assert (found.value, found.withheld) == (
            {"percent": 41, "on": True, "state": "RUN"},
            0,
        )

    def test_a_field_without_a_name_stays_behind_uncounted_by_name(self):
        found = redact(Record({}), {"net": {"ip": ADDRESS}, "sn": SERIAL}, SECRETS)

        assert (found.value, found.withheld) == ({}, 2)

    @pytest.mark.parametrize(
        ("rule", "value"),
        [
            (Number(0, 100), 101),
            (Number(0, 100), "a lot"),
            (Number(0, 100), True),
            (Flag(), 1),
            (OneOf("RUN"), "OTHER"),
            (OneOf("RUN"), ["RUN"]),
            (Record({}), "text"),
            (Every(Flag(), 4), {"0": True}),
            (Reads(lambda value: None), "anything"),
        ],
    )
    def test_a_value_that_does_not_fit_its_rule_stays_behind(self, rule, value):
        found = redact(Record({"field": rule}), {"field": value}, SECRETS)

        assert (found.value, found.withheld) == ({}, 1)

    def test_a_number_sent_as_text_leaves_as_a_number(self):
        found = redact(Number(0, 100), "24.50", SECRETS)

        assert found.value == 24.5

    def test_an_unset_field_leaves_as_unset(self):
        found = redact(Record({"percent": Number(0, 100)}), {"percent": None}, SECRETS)

        assert (found.value, found.withheld) == ({"percent": None}, 0)

    def test_a_list_leaves_up_to_its_limit(self):
        found = redact(Every(Number(0, 9), 2), [1, 2, 3], SECRETS)

        assert (found.value, found.withheld) == ([1, 2], 1)


class TestSecrets:
    @pytest.mark.parametrize("value", [int(ACCESS_CODE), 3221225994, 167903424])
    def test_a_permitted_number_that_repeats_a_secret_stays_behind(self, value):
        found = redact(Number(0, 2**32), value, SECRETS)

        assert (found.value, found.withheld) == (None, 1)

    def test_a_permitted_text_that_contains_a_secret_stays_behind(self):
        found = redact(Reads(str), f"v{SERIAL.lower()}", SECRETS)

        assert (found.value, found.withheld) == (None, 1)

    def test_an_access_code_with_leading_zeros_is_found_in_a_number(self):
        found = redact(Number(0, 2**32), 1234, Secrets(("00001234",)))

        assert found.value is None

    def test_a_short_secret_does_not_hide_every_number(self):
        found = redact(Number(0, 1000), 415, Secrets(("1",)))

        assert found.value == 415

    def test_the_address_inside_a_url_is_a_secret_too(self):
        found = redact(Reads(str), ADDRESS, Secrets((f"http://{ADDRESS}:7125/",)))

        assert found.value is None

    def test_a_setting_that_is_not_an_address_is_still_a_secret(self):
        found = redact(Reads(str), "x http://[broken y", Secrets(("http://[broken",)))

        assert found.value is None

    def test_an_unset_secret_hides_nothing(self):
        found = redact(Number(0, 9), 4, Secrets((None, "", "  ")))

        assert found.value == 4


class TestPrinterMessages:
    @pytest.mark.parametrize("copy", COPIES.values(), ids=COPIES.keys())
    @pytest.mark.parametrize("shape", [BAMBU_MESSAGE, STATUS], ids=["raw", "status"])
    def test_no_place_of_a_message_lets_a_copy_of_a_secret_out(self, shape, copy):
        paths = [(), *_paths(shape)]

        out = [redact(shape, _planted(path, copy), SECRETS).value for path in paths]

        assert (len(paths) > 20, _leaks(out)) == (True, [])

    @pytest.mark.parametrize("copy", COPIES.values(), ids=COPIES.keys())
    def test_an_unknown_field_next_to_known_ones_stays_behind(self, copy):
        message = {"print": {"gcode_state": "RUNNING", "new_field": copy, "sn": copy}}

        found = redact(BAMBU_MESSAGE, message, SECRETS)

        assert (found.value, found.withheld) == (
            {"print": {"gcode_state": "RUNNING"}},
            2,
        )

    def test_a_bambu_report_keeps_what_explains_a_problem(self):
        message = {
            "print": {
                "command": "push_status",
                "gcode_state": "PAUSE",
                "stg_cur": 6,
                "print_error": 117473297,
                "wifi_signal": "-52dBm",
                "hms": [{"attr": 50331904, "code": 65543}],
                "ams": {"ams": [{"id": "0", "humidity": "4", "temp": "24.5"}]},
                "subtask_name": "secret prototype",
                "gcode_file": "/data/Metadata/plate_1.gcode",
            }
        }

        found = redact(BAMBU_MESSAGE, message, SECRETS)

        assert (found.value, found.withheld) == (
            {
                "print": {
                    "command": "push_status",
                    "gcode_state": "PAUSE",
                    "stg_cur": 6,
                    "print_error": "0700_8011",
                    "wifi_signal": -52,
                    "hms": [{"attr": "0300_0100", "code": "0001_0007"}],
                    "ams": {"ams": [{"id": 0, "humidity": 4, "temp": 24.5}]},
                }
            },
            2,
        )

    def test_a_bambu_report_keeps_the_numbers_of_each_nozzle(self):
        warm, impossible = 220 << 16 | 218, 3221225994
        extruder = {
            "state": 0x12112,
            "info": [{"id": 0, "temp": impossible}, {"id": 1, "temp": warm, "sn": "x"}],
        }

        found = redact(
            BAMBU_MESSAGE, {"print": {"device": {"extruder": extruder}}}, SECRETS
        )

        assert found.value == {
            "print": {
                "device": {
                    "extruder": {
                        "state": 0x112,
                        "info": [{"id": 0}, {"id": 1, "temp": warm}],
                    }
                }
            }
        }

    def test_a_status_keeps_both_nozzles_beside_its_maintenance(self):
        status = {
            "temperature_sensor nozzle T1": {
                "side": "left",
                "temperature": 218,
                "target": 220,
            },
            "toolhead": {"extruder": "extruder1"},
            "faults": {
                "active": [],
                "maintenance": [
                    {"code": "0501_0400_0003_0007", "task": "clean_air_filter"}
                ],
            },
        }

        assert redact(STATUS, status, SECRETS).value == status

    def test_a_status_keeps_the_codes_of_every_maker(self):
        status = {
            "print_stats": {"state": "paused", "stage": "paused_no_flow"},
            "faults": {
                "active": [
                    {"code": "1211", "cause": "filament_runout"},
                    {"code": "0700_8011", "cause": "filament_runout"},
                ],
                "maintenance": [{"code": "109", "task": "replace_air_filter"}],
            },
        }

        assert redact(STATUS, status, SECRETS).value == status

    def test_a_status_withholds_a_code_no_maker_writes(self):
        status = {"faults": {"active": [{"code": "part.gcode"}]}}

        assert "part.gcode" not in str(redact(STATUS, status, SECRETS).value)

    def test_the_firmware_answer_keeps_versions_without_the_serials_beside_them(self):
        modules = [
            {"name": "ota", "sw_ver": "01.09.01.00", "sn": SERIAL},
            {"name": "ams/0", "sw_ver": "00.00.06.49", "sn": "00600A000000001"},
        ]

        found = redact(
            BAMBU_MESSAGE,
            {"info": {"command": "get_version", "module": modules}},
            SECRETS,
        )

        assert found.value == {
            "info": {
                "command": "get_version",
                "module": [
                    {"name": "ota", "sw_ver": "01.09.01.00"},
                    {"sw_ver": "00.00.06.49"},
                ],
            }
        }

    def test_a_status_keeps_its_readings_without_the_name_of_the_file(self):
        status = {
            "print_stats": {"state": "printing", "filename": "secret prototype.gcode"},
            "extruder": {"temperature": 219.8, "target": 220},
            "temperature_sensor My room": {"temperature": 21},
        }

        found = redact(STATUS, status, SECRETS)

        assert (found.value, found.withheld) == (
            {
                "print_stats": {"state": "printing"},
                "extruder": {"temperature": 219.8, "target": 220},
            },
            2,
        )
