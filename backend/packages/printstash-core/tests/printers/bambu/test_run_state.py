"""A print someone cancels at the printer is not a failed print.

Bambu has no cancelled state. It reports FAILED, and says that a person did it
only through an error code. The code comes in a report of its own, before or
after the state, and is cleared seconds later. Reading one report at a time
would record a failure, ask for its cause and count it against the printer.
"""

import pytest

from .conftest import make_client

CANCELLED = 0x0300400C
CANCELLED_ON_NEW_FIRMWARE = 0x0500400E
CLOG = 0x03008004


def _states(*reports):
    client = make_client()
    normalized = [client._normalize_status({"print": report}) for report in reports]
    return [status.get("print_stats", {}).get("state") for status in normalized]


class TestNormalizeStatus:
    @pytest.mark.parametrize("code", [CANCELLED, CANCELLED_ON_NEW_FIRMWARE])
    def test_reads_a_cancelled_run_from_one_report(self, code):
        assert _states({"gcode_state": "FAILED", "print_error": code}) == ["cancelled"]

    def test_remembers_a_code_that_was_cleared_before_the_end(self):
        assert _states(
            {"gcode_state": "RUNNING"},
            {"print_error": CANCELLED},
            {"print_error": 0},
            {"gcode_state": "FAILED"},
        ) == ["printing", None, None, "cancelled"]

    def test_corrects_the_state_when_the_code_comes_last(self):
        assert _states(
            {"gcode_state": "RUNNING"},
            {"gcode_state": "FAILED"},
            {"print_error": CANCELLED},
            {"print_error": 0},
        ) == ["printing", "error", "cancelled", None]

    def test_stays_cancelled_in_later_reports_of_the_same_run(self):
        assert _states(
            {"gcode_state": "FAILED", "print_error": CANCELLED},
            {"gcode_state": "FAILED", "print_error": 0},
        ) == ["cancelled", "cancelled"]

    def test_does_not_repeat_the_code_as_an_error_message(self):
        client = make_client()
        status = client._normalize_status(
            {"print": {"gcode_state": "FAILED", "print_error": CANCELLED}}
        )
        assert status["print_stats"]["message"] == ""

    def test_forgets_the_cancellation_when_the_next_run_starts(self):
        assert _states(
            {"gcode_state": "FAILED", "print_error": CANCELLED},
            {"gcode_state": "PREPARE", "print_error": CANCELLED},
            {"gcode_state": "RUNNING", "print_error": 0},
            {"gcode_state": "FAILED", "print_error": CLOG},
        ) == ["cancelled", "printing", "printing", "error"]

    @pytest.mark.parametrize("code", [0, CLOG, "", None, "unreadable"])
    def test_any_other_end_is_a_failure(self, code):
        assert _states(
            {"gcode_state": "RUNNING"}, {"gcode_state": "FAILED", "print_error": code}
        ) == ["printing", "error"]
