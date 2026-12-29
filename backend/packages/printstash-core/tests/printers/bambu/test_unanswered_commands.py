"""An acknowledgement without a result is settled by looking at the printer.

Some firmware acknowledges a command it will not run, and the printer also
repeats project requests on the same topic without a result. Reading that as
"nothing started" could hide a print that is running, and a second start would
follow. So nothing started only when the printer still shows the idle run it had
before the command. Every other answer keeps the outcome open.

Pause, resume and cancel have no such check, so without a result their outcome
is unknown: a person who reads "not accepted" may act on a cancel that worked.
"""

import json

import pytest

from printstash_core.printers.models import ProviderError

from .conftest import ScriptedMqttClient, make_client

SUBTASK = "1742"
IDLE = {"gcode_state": "FINISH", "subtask_id": "9", "gcode_file": "old.3mf"}
SIGNATURE_REQUIRED = "20000000"


class QuietPrinter(ScriptedMqttClient):
    """Shows each report in turn and acknowledges commands as it is told."""

    def __init__(self, *reports, answers=({},), drop_after=False):
        super().__init__()
        self.reports = list(reports)
        self.answers = answers
        self.drop_after = drop_after

    def publish(self, topic, payload, *, qos, retain):
        info = super().publish(topic, payload, qos=qos, retain=retain)
        request = json.loads(payload)
        if "pushing" in request:
            for report in self.reports[:1]:
                self._deliver({"print": {"command": "push_status", "msg": 0, **report}})
            del self.reports[:1]
            return info
        echoed = {key: request["print"][key] for key in ("command", "sequence_id")}
        for answer in self.answers:
            self._deliver({"print": {**echoed, **answer}})
        if self.drop_after:
            self.on_disconnect(self, None, None, 1)
        return info

    @property
    def commands(self):
        return [
            call[2]["print"]["command"]
            for call in self.calls
            if call[0] == "publish" and "print" in call[2]
        ]


def _client(wire):
    return make_client(mqtt_client_factory=lambda: wire, answer_timeout=0.02)


class TestStartProject:
    @pytest.mark.asyncio
    async def test_reports_success_when_the_printer_runs_this_start(self):
        wire = QuietPrinter(IDLE, {"gcode_state": "PREPARE", "subtask_id": SUBTASK})
        assert await _client(wire).start_project("cube.3mf", 1, SUBTASK) == {"ok": True}

    @pytest.mark.asyncio
    async def test_waits_for_the_result_that_follows_an_echo(self):
        wire = QuietPrinter(IDLE, answers=({}, {"result": "SUCCESS"}))
        assert await _client(wire).start_project("cube.3mf", 1, SUBTASK) == {"ok": True}

    @pytest.mark.asyncio
    async def test_says_not_accepted_when_the_printer_shows_the_same_idle_run(self):
        wire = QuietPrinter(IDLE, IDLE)
        with pytest.raises(ProviderError) as refused:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert refused.value.code == "bambu_command_not_accepted"

    @pytest.mark.asyncio
    async def test_names_the_missing_permission_when_the_printer_wants_signatures(self):
        wire = QuietPrinter(IDLE, {**IDLE, "fun": SIGNATURE_REQUIRED})
        with pytest.raises(ProviderError) as refused:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert refused.value.code == "bambu_commands_unauthorized"

    @pytest.mark.asyncio
    async def test_names_the_missing_permission_in_an_explicit_refusal(self):
        answer = {"result": "failed", "reason": "MQTT message verify failed"}
        wire = QuietPrinter(IDLE, answers=(answer,))
        with pytest.raises(ProviderError) as refused:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert refused.value.code == "bambu_commands_unauthorized"

    @pytest.mark.asyncio
    async def test_keeps_any_other_explicit_refusal_as_a_rejection(self):
        wire = QuietPrinter(IDLE, answers=({"result": "failed", "reason": "no file"},))
        with pytest.raises(ProviderError, match="no file") as refused:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert refused.value.code == "provider_command_rejected"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "after",
        [
            pytest.param([{"gcode_state": "RUNNING", "subtask_id": "8"}], id="other"),
            pytest.param([{**IDLE, "subtask_id": SUBTASK}], id="ours-but-idle"),
            pytest.param([{**IDLE, "gcode_state": "FAILED"}], id="ended-since"),
            pytest.param([{**IDLE, "gcode_state": "INIT"}], id="unknown-state"),
            pytest.param([], id="silent"),
        ],
    )
    async def test_leaves_the_outcome_open_unless_nothing_changed(self, after):
        wire = QuietPrinter(IDLE, *after)
        with pytest.raises(ProviderError) as unknown:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert unknown.value.code == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_leaves_the_outcome_open_when_the_connection_drops(self):
        wire = QuietPrinter(IDLE, IDLE, drop_after=True)
        with pytest.raises(ProviderError) as unknown:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert unknown.value.code == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_leaves_the_outcome_open_without_any_acknowledgement(self):
        wire = QuietPrinter(IDLE, IDLE, answers=())
        with pytest.raises(ProviderError) as unknown:
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert unknown.value.code == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_never_sends_the_start_twice(self):
        wire = QuietPrinter(IDLE, IDLE)
        with pytest.raises(ProviderError):
            await _client(wire).start_project("cube.3mf", 1, SUBTASK)
        assert wire.commands == ["project_file"]


class TestStart:
    @pytest.mark.asyncio
    async def test_cannot_claim_a_print_that_carries_no_identity(self):
        wire = QuietPrinter(
            IDLE, {"gcode_state": "RUNNING", "gcode_file": "cube.gcode"}
        )
        with pytest.raises(ProviderError) as unknown:
            await _client(wire).start("cube.gcode")
        assert unknown.value.code == "dispatch_outcome_unknown"


class TestRunningPrintCommands:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", ["pause", "resume", "cancel"])
    @pytest.mark.parametrize(
        "answers",
        [
            pytest.param(({},), id="acknowledged-without-result"),
            pytest.param((), id="no-acknowledgement"),
        ],
    )
    async def test_leaves_the_outcome_open_without_a_result(self, command, answers):
        with pytest.raises(ProviderError) as unknown:
            await getattr(_client(QuietPrinter(answers=answers)), command)()
        assert unknown.value.code == "bambu_command_outcome_unknown"

    @pytest.mark.asyncio
    async def test_never_sends_the_command_twice(self):
        wire = QuietPrinter()
        with pytest.raises(ProviderError):
            await _client(wire).cancel()
        assert wire.commands == ["stop"]
