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
