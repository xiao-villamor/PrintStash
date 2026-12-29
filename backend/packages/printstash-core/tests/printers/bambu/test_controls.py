"""Commands to a printer: allowed by a new report, sent once, never guessed.

Every command reads a full report on its own connection before it is published.
That report must show a known state. Commands about the print also need it not
to say that Developer Mode is off. A light does not, because its command carries
no signature.
A printer that already shows the asked value is sent nothing. A light and a speed
change at once, so the printer's word for them is not enough: a report has to show
the new value. After the publish
the session never reconnects, because the MQTT client would send the command
again, and a missing answer stays an unknown outcome.

If this file goes red, PrintStash can repeat a command, or send one to a printer
whose state it does not know.
"""

import json

import pytest

from printstash_core.printers.models import PrinterLight, ProviderError, SpeedProfile

from .conftest import ScriptedMqttClient, make_client

DEVELOPER_MODE_OFF = {"fun": "20000000"}
DEVELOPER_MODE_ON = {"fun": "0"}
SECOND_DARK = {"lights_report": [{"node": "chamber_light2", "mode": "off"}]}
LIT = {"lights_report": [{"node": "chamber_light", "mode": "on"}]}
DARK = {"lights_report": [{"node": "chamber_light", "mode": "off"}]}
PRINTING = {"gcode_state": "RUNNING", "spd_lvl": 2, **DARK}
SUCCESS = ({"result": "success"},)

COMMANDS = {
    "pause": lambda client: client.pause(),
    "resume": lambda client: client.resume(),
    "cancel": lambda client: client.cancel(),
    "light": lambda client: client.set_light(PrinterLight.CHAMBER, True),
    "speed": lambda client: client.set_speed_profile(SpeedProfile.SPORT),
}
CHANGEABLE = {
    "pause": PRINTING,
    "resume": {**PRINTING, "gcode_state": "PAUSE"},
    "cancel": PRINTING,
    "light": PRINTING,
    "speed": PRINTING,
}
ANY_COMMAND = pytest.mark.parametrize("name", list(COMMANDS))


def _changed(request):
    report = {"command": "push_status", "msg": 1}
    match request:
        case {"command": "ledctrl", "led_node": node, "led_mode": mode}:
            return report | {"lights_report": [{"node": node, "mode": mode}]}
        case {"command": "print_speed", "param": level}:
            return report | {"spd_lvl": int(level)}
        case _:
            return report


class ControlSession(ScriptedMqttClient):
    """Shows its reports in turn and answers a command as it is told.

    A real printer reports a light or a speed as soon as it changes. ``obeys`` is
    that report.
    """

    def __init__(self, *reports, answers=SUCCESS, drop=False, obeys=False):
        super().__init__()
        self.reports = list(reports)
        self.answers = answers
        self.drop = drop
        self.obeys = obeys
        self.reconnects = None

    def publish(self, topic, payload, *, qos, retain):
        info = super().publish(topic, payload, qos=qos, retain=retain)
        [(root, request)] = json.loads(payload).items()
        if root == "pushing":
            for report in self.reports[:1]:
                self._deliver({"print": {"command": "push_status", "msg": 0, **report}})
            del self.reports[:1]
            return info
        echoed = {key: request[key] for key in ("command", "sequence_id")}
        for answer in self.answers:
            self._deliver({root: {**echoed, **answer}})
        if self.obeys:
            self._deliver({"print": _changed(request)})
        if self.drop:
            self.on_disconnect(self, None, None, 1)
        return info

    @property
    def sent(self):
        bodies = [call[2] for call in self.calls if call[0] == "publish"]
        return [body for body in bodies if "pushing" not in body]


def _client(wire):
    client = make_client(answer_timeout=0.02, sequence_id_factory=lambda: "7")

    def session(*, reconnect=True):
        wire.reconnects = reconnect
        return wire

    client._default_mqtt_client = session
    return client


async def _refusal(wire, name):
    with pytest.raises(ProviderError) as refused:
        await COMMANDS[name](_client(wire))
    return refused.value.code


class TestCommand:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "payload"),
        [
            ("pause", {"command": "pause"}),
            ("resume", {"command": "resume"}),
            ("cancel", {"command": "stop"}),
            ("speed", {"command": "print_speed", "param": "3"}),
        ],
    )
    async def test_sends_one_print_command(self, name, payload):
        wire = ControlSession(CHANGEABLE[name], obeys=True)
        assert await COMMANDS[name](_client(wire)) == {"ok": True}
        assert wire.sent == [{"print": {"sequence_id": "7", **payload}}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("shown", "asked", "mode"), [(DARK, True, "on"), (LIT, False, "off")]
    )
    async def test_sends_one_light_command(self, shown, asked, mode):
        wire = ControlSession({"gcode_state": "IDLE", **shown}, obeys=True)
        await _client(wire).set_light(PrinterLight.CHAMBER, asked)
        assert wire.sent == [
            {
                "system": {
                    "sequence_id": "7",
                    "command": "ledctrl",
                    "led_node": "chamber_light",
                    "led_mode": mode,
                    "led_on_time": 500,
                    "led_off_time": 500,
                    "loop_times": 0,
                    "interval_time": 0,
                }
            }
        ]

    @pytest.mark.asyncio
    async def test_names_the_second_light_by_its_own_node(self):
        wire = ControlSession({"gcode_state": "IDLE", **SECOND_DARK}, obeys=True)
        await _client(wire).set_light(PrinterLight.CHAMBER_2, True)
        assert [body["system"]["led_node"] for body in wire.sent] == ["chamber_light2"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("profile", "level"),
        [("silent", "1"), ("standard", "2"), ("sport", "3"), ("ludicrous", "4")],
    )
    async def test_names_each_speed_by_its_level(self, profile, level):
        wire = ControlSession({"gcode_state": "RUNNING"}, obeys=True)
        await _client(wire).set_speed_profile(SpeedProfile(profile))
        assert wire.sent[0]["print"]["param"] == level

    @pytest.mark.asyncio
    @ANY_COMMAND
    async def test_works_on_a_printer_in_developer_mode(self, name):
        wire = ControlSession({**CHANGEABLE[name], **DEVELOPER_MODE_ON}, obeys=True)
        assert await COMMANDS[name](_client(wire)) == {"ok": True}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "shown"),
        [
            ("pause", {"gcode_state": "PAUSE"}),
            ("resume", {"gcode_state": "RUNNING"}),
            ("light", {"gcode_state": "IDLE", **LIT}),
            ("speed", {"gcode_state": "RUNNING", "spd_lvl": 3}),
        ],
    )
    async def test_sends_nothing_when_the_printer_already_shows_it(self, name, shown):
        wire = ControlSession(shown)
        assert await COMMANDS[name](_client(wire)) == {"ok": True}
        assert wire.sent == []


class TestUnknownState:
    @pytest.mark.asyncio
    @ANY_COMMAND
    @pytest.mark.parametrize(
        "reports",
        [
            pytest.param((), id="silent"),
            pytest.param(({**PRINTING, "msg": 1},), id="partial-report"),
            pytest.param(({**PRINTING, "gcode_state": ""},), id="no-state"),
            pytest.param(({**PRINTING, "gcode_state": "INIT"},), id="unlisted-state"),
        ],
    )
    async def test_sends_nothing(self, name, reports):
        wire = ControlSession(*reports)
        assert await _refusal(wire, name) == "bambu_state_unknown"
        assert wire.sent == []

    @pytest.mark.asyncio
    async def test_sends_no_light_command_when_no_light_is_reported(self):
        wire = ControlSession({"gcode_state": "IDLE"})
        assert await _refusal(wire, "light") == "bambu_light_not_reported"
        assert wire.sent == []

    @pytest.mark.asyncio
    async def test_sends_no_command_to_the_light_that_is_missing(self):
        wire = ControlSession({"gcode_state": "IDLE", **DARK})
        with pytest.raises(ProviderError) as refused:
            await _client(wire).set_light(PrinterLight.CHAMBER_2, True)
        assert refused.value.code == "bambu_light_not_reported"
        assert wire.sent == []


class TestReadOnlyPrinter:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["pause", "resume", "cancel", "speed"])
    async def test_sends_no_print_command_without_developer_mode(self, name):
        wire = ControlSession({**CHANGEABLE[name], **DEVELOPER_MODE_OFF})
        assert await _refusal(wire, name) == "bambu_developer_mode_off"
        assert wire.sent == []

    @pytest.mark.asyncio
    async def test_switches_the_light_without_developer_mode(self):
        wire = ControlSession({**PRINTING, **DEVELOPER_MODE_OFF}, obeys=True)
        assert await COMMANDS["light"](_client(wire)) == {"ok": True}
        assert len(wire.sent) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answers", "code"),
        [
            pytest.param((), "bambu_command_outcome_unknown", id="silent"),
            pytest.param(
                ({"result": "failed", "reason": "MQTT message verify failed"},),
                "bambu_commands_unauthorized",
                id="wants-a-signature",
            ),
        ],
    )
    async def test_claims_no_light_that_the_printer_did_not_confirm(
        self, answers, code
    ):
        wire = ControlSession({**PRINTING, **DEVELOPER_MODE_OFF}, answers=answers)
        assert await _refusal(wire, "light") == code
        assert len(wire.sent) == 1


class TestIdlePrinter:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["pause", "resume", "cancel", "speed"])
    @pytest.mark.parametrize("state", ["IDLE", "FINISH", "FAILED"])
    async def test_sends_no_print_command(self, name, state):
        wire = ControlSession({"gcode_state": state})
        assert await _refusal(wire, name) == "bambu_not_printing"
        assert wire.sent == []


class TestOutcome:
    @pytest.mark.asyncio
    @ANY_COMMAND
    async def test_asks_for_a_session_that_never_reconnects(self, name):
        wire = ControlSession(CHANGEABLE[name], obeys=True)
        await COMMANDS[name](_client(wire))
        assert wire.reconnects is False

    @pytest.mark.asyncio
    @ANY_COMMAND
    @pytest.mark.parametrize(
        "loss",
        [
            pytest.param({"answers": ()}, id="no-answer"),
            pytest.param({"answers": (), "drop": True}, id="connection-lost"),
            pytest.param({"answers": ({},)}, id="acknowledged-without-result"),
        ],
    )
    async def test_stays_unknown_without_sending_it_again(self, name, loss):
        wire = ControlSession(CHANGEABLE[name], CHANGEABLE[name], **loss)
        assert await _refusal(wire, name) == "bambu_command_outcome_unknown"
        assert len(wire.sent) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "after"),
        [
            ("pause", {"gcode_state": "PAUSE"}),
            ("resume", {"gcode_state": "RUNNING"}),
            ("cancel", {"gcode_state": "FAILED"}),
            ("light", {"gcode_state": "RUNNING", **LIT}),
            ("speed", {"gcode_state": "RUNNING", "spd_lvl": 3}),
        ],
    )
    async def test_accepts_an_acknowledgement_once_the_change_shows(self, name, after):
        wire = ControlSession(CHANGEABLE[name], after, answers=({},))
        assert await COMMANDS[name](_client(wire)) == {"ok": True}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["light", "speed"])
    async def test_claims_no_accepted_value_before_the_printer_shows_it(self, name):
        wire = ControlSession(CHANGEABLE[name], CHANGEABLE[name])
        assert await _refusal(wire, name) == "bambu_command_outcome_unknown"
        assert len(wire.sent) == 1

    @pytest.mark.asyncio
    async def test_reads_again_when_no_report_follows_the_answer(self):
        after = {"gcode_state": "RUNNING", **LIT}
        wire = ControlSession(CHANGEABLE["light"], after)
        assert await COMMANDS["light"](_client(wire)) == {"ok": True}

    @pytest.mark.asyncio
    async def test_a_report_of_the_change_is_enough_without_an_answer(self):
        wire = ControlSession(CHANGEABLE["light"], answers=(), obeys=True)
        assert await COMMANDS["light"](_client(wire)) == {"ok": True}

    @pytest.mark.asyncio
    async def test_ignores_the_answer_to_another_command(self):
        stranger = {"sequence_id": "0", "result": "success"}
        wire = ControlSession(PRINTING, answers=(stranger,))
        assert await _refusal(wire, "pause") == "bambu_command_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answer", "code", "detail"),
        [
            pytest.param(
                {"result": "failed", "reason": "busy"},
                "provider_command_rejected",
                "bambu command rejected by printer: busy",
                id="explained",
            ),
            pytest.param(
                {"result": "failed"},
                "provider_command_rejected",
                "bambu command rejected by printer: unknown reason",
                id="unexplained",
            ),
            pytest.param(
                {"result": "failed", "reason": "MQTT message verify failed"},
                "bambu_commands_unauthorized",
                "bambu_commands_unauthorized",
                id="unsigned",
            ),
        ],
    )
    async def test_reports_the_printers_refusal(self, answer, code, detail):
        with pytest.raises(ProviderError) as refused:
            await _client(ControlSession(PRINTING, answers=(answer,))).pause()
        assert (refused.value.code, refused.value.detail) == (code, detail)

    @pytest.mark.asyncio
    async def test_reports_an_unreachable_printer_as_a_transport_failure(self):
        class Unreachable(ControlSession):
            def connect(self, host, port, *, keepalive):
                raise OSError("host unreachable")

        assert await _refusal(Unreachable(), "pause") == "provider_transport_error"
