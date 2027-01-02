"""A print someone cancels at the printer is not a failed print.

Bambu has no cancelled state. It reports FAILED, and says that a person did it
only through an error code. The code comes in a report of its own, before or
after the state, and is cleared seconds later. Reading one report at a time
would record a failure, ask for its cause and count it against the printer.

A live session therefore holds a failure without a code for a few seconds. A
failure that is never told would leave its job printing for ever.
"""

import pytest

from printstash_core.printers.bambu_answers import ACTIVE_STATES, IDLE_STATES
from printstash_core.printers.bambu_run_state import FAILURE_GRACE_S, RunEnding

from .conftest import make_client

CANCELLED = 0x0300400C
CANCELLED_ON_NEW_FIRMWARE = 0x0500400E
CLOG = 0x03008004
UNREADABLE = 0x05004003

ANOTHER_RUN = ("PREPARE", "SLICING", "RUNNING", "PAUSE", "IDLE")
SAME_RUN = ("FAILED", "FINISH")


def _states(*reports):
    client = make_client()
    normalized = [client._normalize_status({"print": report}) for report in reports]
    return [status.get("print_stats", {}).get("state") for status in normalized]


def _watched_failure(error=None, at=100.0):
    """A run seen printing that reports its failure at ``at``."""
    ending = RunEnding()
    ending.follow("RUNNING", None, now=0)
    return ending, ending.follow("FAILED", error, now=at)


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


class TestFollow:
    @pytest.mark.parametrize("error", [None, 0, "", "unreadable"])
    def test_holds_a_failure_without_a_code(self, error):
        assert _watched_failure(error)[1] is None

    def test_tells_a_failure_with_its_own_code_at_once(self):
        assert _watched_failure(CLOG)[1] == "failed"

    @pytest.mark.parametrize("elapsed", [0, 4.2, 8.2, 19.9])
    def test_a_cancellation_named_in_time_replaces_the_failure(self, elapsed):
        ending, _ = _watched_failure()

        assert ending.follow(None, CANCELLED, now=100 + elapsed) == "cancelled"
        assert not ending.settle()

    def test_a_failure_code_ends_the_wait(self):
        ending, _ = _watched_failure()

        assert ending.follow(None, CLOG, now=101) == "failed"
        assert not ending.settle()

    @pytest.mark.parametrize(
        ("elapsed", "told"),
        [(FAILURE_GRACE_S - 0.1, None), (FAILURE_GRACE_S, "failed")],
        ids=["before", "at-the-limit"],
    )
    def test_a_repeated_failure_waits_for_the_first_one(self, elapsed, told):
        ending, _ = _watched_failure()

        assert ending.follow("FAILED", 0, now=100 + elapsed) == told

    def test_a_code_left_by_the_last_run_does_not_cancel_the_next(self):
        ending = RunEnding()
        for state in ("FAILED", "PREPARE", "RUNNING", "RUNNING"):
            ending.follow(state, CANCELLED, now=0)
        ending.follow("RUNNING", 0, now=1)

        assert ending.follow("FAILED", CLOG, now=100) == "failed"

    def test_a_cancellation_counts_again_after_the_old_code_is_cleared(self):
        ending = RunEnding()
        for state, error in (("FAILED", CANCELLED), ("RUNNING", CANCELLED), (None, 0)):
            ending.follow(state, error, now=0)

        assert ending.follow("FAILED", CANCELLED, now=100) == "cancelled"

    @pytest.mark.parametrize("later", [0, CLOG])
    def test_a_code_found_on_connecting_goes_when_the_run_outlives_it(self, later):
        ending = RunEnding()
        ending.follow("RUNNING", CANCELLED, now=0)
        ending.follow("RUNNING", later, now=1)

        assert ending.follow("FAILED", UNREADABLE, now=100) == "failed"

    def test_a_code_found_on_connecting_counts_when_the_run_ends_with_it(self):
        ending = RunEnding()
        ending.follow("RUNNING", CANCELLED, now=0)

        assert ending.follow("FAILED", None, now=4) == "cancelled"
        assert ending.follow("FAILED", 0, now=6) == "cancelled"

    def test_waits_when_the_failure_shows_only_an_older_code(self):
        ending = RunEnding()
        ending.follow("RUNNING", CLOG, now=0)

        assert ending.follow("FAILED", CLOG, now=100) is None
        assert ending.follow("FAILED", CANCELLED, now=108) == "cancelled"

    def test_does_not_hold_a_failure_already_told(self):
        ending, _ = _watched_failure()
        assert ending.settle()

        assert ending.follow("FAILED", 0, now=200) == "failed"

    def test_does_not_hold_a_run_it_never_saw_printing(self):
        assert RunEnding().follow("FAILED", None, now=0) == "failed"

    def test_keeps_other_reports_apart_from_a_held_failure(self):
        ending, _ = _watched_failure()

        assert ending.follow(None, None, now=101) is None
        assert ending.held_for(101) == FAILURE_GRACE_S - 1


class TestHeldFor:
    def test_counts_down_to_the_moment_of_telling(self):
        ending, _ = _watched_failure()

        assert ending.held_for(104) == FAILURE_GRACE_S - 4
        assert ending.held_for(500) == 0

    def test_has_nothing_to_count_after_the_failure_is_told(self):
        ending, _ = _watched_failure()
        ending.settle()

        assert ending.held_for(104) is None


class TestLeavesFailure:
    def test_every_state_bambu_reports_has_a_decided_effect(self):
        """A state nobody thought about is how a finished print became a failure."""
        assert IDLE_STATES | ACTIVE_STATES == {
            state.lower() for state in (*ANOTHER_RUN, *SAME_RUN)
        }

    @pytest.mark.parametrize("state", ANOTHER_RUN)
    def test_another_state_settles_the_held_failure(self, state):
        ending, _ = _watched_failure()

        assert ending.leaves_failure(state)
        assert ending.follow(state, CANCELLED, now=101) == state.lower()

    def test_a_finish_withdraws_the_held_failure(self):
        ending, _ = _watched_failure()

        assert not ending.leaves_failure("FINISH")
        assert ending.follow("FINISH", 0, now=101) == "finish"
        assert ending.held_for(101) is None

    @pytest.mark.parametrize("state", ["FAILED", None, ""])
    def test_the_same_run_keeps_it_held(self, state):
        ending, _ = _watched_failure()

        assert not ending.leaves_failure(state)
        assert ending.held_for(100) == FAILURE_GRACE_S


class TestNextRun:
    def test_does_not_inherit_the_cancellation_of_the_last_one(self):
        ending = RunEnding()
        ending.follow("FAILED", CANCELLED, now=0)

        ending.next_run()

        assert ending.follow("FAILED", UNREADABLE, now=1) == "failed"
