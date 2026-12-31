"""The run a printer has accepted is not the run it is showing.

A Bambu printer names the next run in the `project_file` answer, and an H2D also
in its status, while the state still says how the previous run ended. The two
read as one report would close a print before it begins.
"""

import pytest

from printstash_core.printers.bambu_run_start import RunStart

OLD = {"subtask_id": "9", "task_id": "9", "subtask_name": "bracket"}
NEW = {"subtask_id": "1742", "task_id": "1742", "subtask_name": "cube"}
LAN = {"subtask_id": "0", "task_id": "0", "subtask_name": "cube"}
URL = "file:///sdcard/cache/cube.3mf"
PATH = "/cache/cube.3mf"
RESTING = pytest.mark.parametrize("state", ["IDLE", "FINISH", "FAILED"])


def _sent(names=NEW, **answer):
    return {"command": "project_file", "url": URL, "result": "success"} | names | answer


def _follow(*reports):
    """What the last of ``reports`` says about the run on show."""
    start = RunStart()
    return [start.follow(report) for report in reports][-1]


class TestAcceptedRun:
    @RESTING
    def test_an_answer_says_nothing_about_the_run_on_show(self, state):
        shown = _follow({"gcode_state": state, **OLD}, _sent())

        assert shown.report == {
            "command": "project_file",
            "url": URL,
            "result": "success",
        }
        assert shown.artifact_path is None

    @RESTING
    def test_a_late_report_about_the_old_run_keeps_its_names(self, state):
        late = {"gcode_state": state, **OLD}

        assert _follow(late, _sent(), late).report == late

    @RESTING
    def test_an_old_state_is_told_without_the_next_name(self, state):
        named = {"gcode_state": state, "mc_percent": 100, **NEW}

        shown = _follow({"gcode_state": state, **OLD}, named)

        assert shown.report == {"gcode_state": state, "mc_percent": 100}

    def test_holds_back_a_file_name_that_follows_alone(self):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD}, NEW, {"gcode_file": "cube.3mf"}
        )

        assert shown.report == {}

    def test_reads_the_name_of_the_run_it_first_sees(self):
        first = {"gcode_state": "FINISH", **NEW}

        assert _follow(first).report == first

    def test_reads_a_cleared_name_as_the_same_run(self):
        cleared = {"gcode_state": "IDLE", "subtask_id": "0", "subtask_name": ""}

        assert _follow({"gcode_state": "FINISH", **OLD}, cleared).report == cleared

    def test_holds_back_a_run_named_after_none(self):
        empty = {"gcode_state": "IDLE", "subtask_id": "0", "subtask_name": ""}

        assert _follow(empty, {**empty, **NEW}).report == {"gcode_state": "IDLE"}


class TestBeginningRun:
    @RESTING
    @pytest.mark.parametrize("begins", ["PREPARE", "SLICING", "RUNNING"])
    def test_carries_what_it_was_accepted_with(self, state, begins):
        shown = _follow({"gcode_state": state, **OLD}, _sent(), {"gcode_state": begins})

        assert shown.report == {"gcode_state": begins, **NEW}
        assert shown.artifact_path == PATH

    def test_prefers_the_id_the_printer_gave_a_lan_print(self):
        begins = {"gcode_state": "PREPARE", "subtask_id": "", "task_id": "9012"}

        shown = _follow({"gcode_state": "FINISH", **OLD}, _sent(LAN), begins)

        assert shown.report["task_id"] == "9012"
        assert shown.report["subtask_name"] == "cube"
        assert shown.artifact_path == PATH

    @pytest.mark.parametrize(
        "other", [{"subtask_id": "8"}, {"subtask_id": "0", "subtask_name": "vase"}]
    )
    def test_does_not_lend_them_to_another_run(self, other):
        begins = {"gcode_state": "PREPARE", **other}

        shown = _follow({"gcode_state": "FINISH", **OLD}, _sent(), begins)

        assert shown.report == begins
        assert shown.artifact_path is None

    @pytest.mark.parametrize("file", ["vase.gcode.3mf", "/cache/vase.3mf"])
    def test_does_not_lend_them_to_a_run_that_only_names_another_file(self, file):
        begins = {"gcode_state": "PREPARE", "gcode_file": file}

        shown = _follow({"gcode_state": "FINISH", **OLD}, _sent(), begins)

        assert shown.report == begins
        assert shown.artifact_path is None

    @pytest.mark.parametrize(
        ("title", "file"),
        [
            ("cube", "cube.3mf"),
            ("cube", "cube.gcode.3mf"),
            ("cube.gcode", "cube.gcode.3mf"),
            ("A cube", "cube.3mf"),
            ("cube", "/data/Metadata/plate_1.gcode"),
            ("cube", ""),
        ],
    )
    def test_lends_them_to_a_run_that_names_the_same_file(self, title, file):
        sent = _sent(NEW | {"subtask_name": title})
        begins = {"gcode_state": "PREPARE", "gcode_file": file}

        shown = _follow({"gcode_state": "FINISH", **OLD}, sent, begins)

        assert shown.report["subtask_id"] == "1742"
        assert shown.artifact_path == PATH

    @pytest.mark.parametrize(
        "other",
        [
            {"subtask_id": "0", "task_id": "0", "subtask_name": "vase"},
            {"subtask_name": "vase"},
        ],
    )
    def test_a_run_named_later_takes_nothing_from_the_accepted_one(self, other):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD},
            _sent(),
            {"gcode_state": "FINISH", **other},
            {"gcode_state": "PREPARE"},
        )

        assert shown.report == {"gcode_state": "PREPARE", **other}
        assert shown.artifact_path is None

    def test_forgets_the_names_of_the_run_before(self):
        finished = {"gcode_state": "FINISH", "task_id": "9012"}

        shown = _follow(
            {"gcode_state": "FINISH", **OLD},
            {"gcode_state": "PREPARE", "gcode_file": "cube.3mf"},
            {"gcode_state": "RUNNING"},
            {"gcode_state": "FINISH"},
            finished,
        )

        assert shown.report == finished

    def test_lends_them_only_once(self):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD},
            _sent(),
            {"gcode_state": "PREPARE"},
            {"gcode_state": "RUNNING"},
        )

        assert shown.report == {"gcode_state": "RUNNING"}
        assert shown.artifact_path is None

    @pytest.mark.parametrize(
        "refusal",
        [
            {"result": "FAIL", "reason": "ERROR STATE"},
            {"result": None, "err_code": 84033543},
            {"result": "success", "err_code": "84033543"},
        ],
    )
    def test_forgets_a_refused_request(self, refusal):
        begins = {"gcode_state": "PREPARE", "subtask_name": "cube"}

        shown = _follow({"gcode_state": "IDLE", **OLD}, _sent(**refusal), begins)

        assert shown.report == begins
        assert shown.artifact_path is None

    @pytest.mark.parametrize("code", [0, "0", None])
    def test_an_empty_code_is_no_refusal(self, code):
        shown = _follow(
            {"gcode_state": "IDLE"}, _sent(err_code=code), {"gcode_state": "PREPARE"}
        )

        assert shown.artifact_path == PATH


class TestArtifactPath:
    @pytest.mark.parametrize(
        ("request_fields", "path"),
        [
            ({"url": URL}, PATH),
            ({"url": "file:///media/usb0/cache/cube.3mf"}, PATH),
            ({"url": "ftps://SERIAL/cache/cube.3mf"}, "ftps://SERIAL/cache/cube.3mf"),
            ({"url": "ftp:///cache/cube.3mf"}, "ftp:///cache/cube.3mf"),
            ({"url": "ftp://cube.3mf", "file": "cube.3mf"}, "cube.3mf"),
            ({"url": "https://cloud.example/x?signature=y"}, None),
            ({"url": "brtc://emmc/cube.3mf"}, None),
            ({"url": "file:///sdcard/other/cube.3mf"}, None),
            ({"url": None}, None),
        ],
    )
    def test_is_given_only_when_the_card_serves_the_file(self, request_fields, path):
        shown = _follow(
            {"gcode_state": "IDLE"}, _sent(**request_fields), {"gcode_state": "PREPARE"}
        )

        assert shown.artifact_path == path


class TestBusyPrinter:
    def test_a_request_does_not_rename_the_run_in_progress(self):
        shown = _follow({"gcode_state": "RUNNING", **OLD}, _sent())

        assert "subtask_id" not in shown.report
        assert shown.artifact_path is None

    def test_a_request_does_not_wait_for_the_end_of_the_run(self):
        shown = _follow(
            {"gcode_state": "RUNNING", **OLD},
            _sent(),
            {"gcode_state": "FAILED"},
            {"gcode_state": "PREPARE"},
        )

        assert shown.report == {"gcode_state": "PREPARE"}

    def test_an_answer_that_comes_after_the_start_still_names_the_file(self):
        shown = _follow({"gcode_state": "PREPARE", **NEW}, _sent())

        assert shown.artifact_path == PATH


class TestRunThatNeverPrinted:
    def test_does_not_finish(self):
        finish = {"gcode_state": "FINISH", "print_error": 0x05004008}
        reports = ({"gcode_state": "IDLE", **OLD}, {"gcode_state": "PREPARE", **NEW})

        assert _follow(*reports, finish).report["gcode_state"] == "FAILED"
        assert _follow(*reports, finish, finish).report["gcode_state"] == "FAILED"

    @pytest.mark.parametrize("printed", ["RUNNING", "PAUSE"])
    def test_finishes_after_it_printed(self, printed):
        shown = _follow(
            {"gcode_state": "PREPARE", **NEW},
            {"gcode_state": printed},
            {"gcode_state": "PREPARE"},
            {"gcode_state": "FINISH"},
        )

        assert shown.report["gcode_state"] == "FINISH"

    def test_fails_under_its_own_name_before_it_prepares(self):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD},
            _sent(),
            {"gcode_state": "FAILED", "print_error": 1, **NEW},
        )

        assert shown.report == {"gcode_state": "FAILED", "print_error": 1, **NEW}

    def test_a_failure_without_a_name_belongs_to_the_accepted_run(self):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD}, _sent(), {"gcode_state": "FAILED"}
        )

        assert shown.report == {"gcode_state": "FAILED", **NEW}

    def test_waits_when_the_failure_can_be_the_old_one(self):
        failed = {"gcode_state": "FAILED"}

        shown = _follow({**failed, **OLD}, _sent(), {**failed, **NEW})

        assert shown.report == failed

    @pytest.mark.parametrize("rested", ["IDLE", "FAILED"])
    @pytest.mark.parametrize("named", [{}, NEW])
    def test_a_new_result_belongs_to_the_accepted_run(self, rested, named):
        shown = _follow(
            {"gcode_state": rested, **OLD},
            _sent(),
            {"gcode_state": "FINISH", "print_error": 0x05004008, **named},
        )

        assert shown.report == {
            "gcode_state": "FAILED",
            "print_error": 0x05004008,
            **NEW,
        }

    @pytest.mark.parametrize("state", ["FINISH", "FAILED"])
    def test_a_new_result_of_the_old_run_leaves_the_accepted_one_waiting(self, state):
        old = {"gcode_state": state, **OLD}
        reports = ({"gcode_state": "IDLE", **OLD}, _sent(), old)

        assert _follow(*reports).report == old
        begun = _follow(*reports, {"gcode_state": "PREPARE"})
        assert begun.report == {"gcode_state": "PREPARE", **NEW}

    @pytest.mark.parametrize("code", [0x05004008, "83902472"])
    def test_does_not_finish_when_only_its_refusal_is_seen(self, code):
        refused = {"gcode_state": "FINISH", "print_error": code, **NEW}

        assert _follow(refused).report["gcode_state"] == "FAILED"
        assert _follow(refused, {"mc_percent": 0}, refused).report["gcode_state"] == (
            "FAILED"
        )

    @pytest.mark.parametrize("code", [0, None, "", "unreadable", 0x0300400C])
    def test_finishes_with_any_other_code(self, code):
        finish = {"gcode_state": "FINISH", "print_error": code, **NEW}

        assert _follow(finish).report == finish


class TestBeginningSeen:
    @pytest.mark.parametrize("state", ["FINISH", "FAILED"])
    def test_does_not_vouch_for_a_run_first_seen_at_its_end(self, state):
        assert not _follow({"gcode_state": state, **NEW}).seen_to_begin
        assert not _follow({"gcode_state": state, **NEW}, {"x": 1}).seen_to_begin

    @pytest.mark.parametrize(
        "before", [{"gcode_state": "RUNNING"}, {"gcode_state": "IDLE", **OLD}]
    )
    def test_vouches_for_a_run_it_followed(self, before):
        assert _follow(before, _sent(), {"gcode_state": "FAILED"}).seen_to_begin


class TestGivenUpAtRest:
    WATCHED = ({"gcode_state": "RUNNING", **OLD}, {"gcode_state": "FINISH", **OLD})

    @RESTING
    @pytest.mark.parametrize("code", [0x05004008, 0x05004003])
    def test_a_new_code_ends_the_accepted_run(self, state, code):
        shown = _follow(
            {"gcode_state": state, "print_error": 0, "layer_num": 60, **OLD},
            _sent(),
            {"print_error": code},
        )

        assert shown.report == {"gcode_state": "FAILED", "print_error": code, **NEW}
        assert shown.artifact_path == PATH
        assert shown.over_at_once
        assert shown.seen_to_begin

    def test_leaves_out_the_position_of_the_run_on_show(self):
        old = {"gcode_state": "FINISH", "mc_percent": 100, "layer_num": 60, **OLD}

        shown = _follow(old, _sent(), {**old, "print_error": 0x05004008})

        assert {"mc_percent", "layer_num"}.isdisjoint(shown.report)

    def test_is_told_once(self):
        gave_up = {"gcode_state": "FINISH", "print_error": 0x05004008, **OLD}

        shown = _follow(*self.WATCHED, _sent(), gave_up, gave_up)

        assert shown.report == gave_up

    def test_a_code_without_an_accepted_run_ends_nothing(self):
        gave_up = {"gcode_state": "FINISH", "print_error": 0x05004008, **OLD}

        assert _follow(*self.WATCHED, gave_up).report == gave_up

    def test_a_code_from_before_the_start_ends_nothing(self):
        old = {"gcode_state": "FINISH", "print_error": 0x05004008, **OLD}

        assert not _follow(old, _sent(), old).over_at_once

    @pytest.mark.parametrize("code", [0, 0x0700400A])
    def test_other_codes_leave_the_run_waiting(self, code):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD}, _sent(), {"print_error": code}
        )

        assert shown.report == {"print_error": code}

    def test_does_not_lend_the_name_to_the_run_after_it(self):
        shown = _follow(
            {"gcode_state": "FINISH", **OLD},
            _sent(),
            {"print_error": 0x05004008},
            {"gcode_state": "PREPARE"},
        )

        assert shown.report == {"gcode_state": "PREPARE"}


class TestFirstLayer:
    REST = {"gcode_state": "IDLE", "layer_num": 0}

    @pytest.mark.parametrize(
        ("reports", "layer"),
        [
            ([REST, {"gcode_state": "PREPARE"}], 0),
            ([REST, {"gcode_state": "RUNNING", "layer_num": 0}], 0),
            ([REST, {"gcode_state": "RUNNING", "layer_num": 1}], 1),
            ([REST, {"gcode_state": "RUNNING", "layer_num": 20}], 20),
            ([REST, {"gcode_state": "PAUSE", "layer_num": "20"}], 20),
            ([REST, {"gcode_state": "RUNNING"}, {"layer_num": 7}, {"layer_num": 8}], 7),
            ([REST, {"gcode_state": "RUNNING", "layer_num": "x"}], 0),
        ],
    )
    def test_is_the_first_one_a_run_prints(self, reports, layer):
        assert _follow(*reports).first_layer == layer

    def test_ignores_the_layer_left_from_the_last_run(self):
        old = {"gcode_state": "FINISH", "layer_num": 40}
        run = [{"gcode_state": "RUNNING", "layer_num": layer} for layer in (40, 0, 1)]

        assert _follow(old, run[0]).first_layer == 0
        assert _follow(old, *run).first_layer == 1

    def test_is_unknown_for_a_run_already_under_way(self):
        assert _follow({"gcode_state": "RUNNING", "layer_num": 9}).first_layer is None
