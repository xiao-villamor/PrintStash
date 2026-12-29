"""Only a known printer's answer becomes a sighting; the rest of the LAN stays unnamed."""

from __future__ import annotations

import json

import pytest

from printstash_core.printers.discovery import signatures
from printstash_core.printers.discovery.signatures import Answer
from printstash_core.printers.models import ProviderId

HOST = "10.0.0.5"


def answer(document: object = None, status: int = 200, **headers: str) -> Answer:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    body = document if isinstance(document, bytes) else json.dumps(document).encode()
    return Answer(status, named, body)


HOSTILE = [
    pytest.param(b"", id="empty"),
    pytest.param(b"<html>OctoPrint PrusaLink</html>", id="html"),
    pytest.param(b"[" * 50_000, id="deep-nesting"),
    pytest.param(b"[]", id="list"),
    pytest.param(b'{"result": [], "error": 3, "text": {}}', id="wrong-types"),
    pytest.param(b"\xff\xfe\x00", id="binary"),
]


class TestPrusalink:
    @pytest.mark.parametrize(
        "challenge",
        [
            pytest.param('Digest realm="Printer API", nonce="1"', id="digest"),
            pytest.param('ApiKey realm="Printer API"', id="api-key"),
        ],
    )
    def test_recognises_the_login_challenge(self, challenge):
        found = signatures.prusalink(
            HOST, 80, answer({}, 401, www_authenticate=challenge)
        )

        assert found is not None
        assert found.provider_id is ProviderId.PRUSALINK
        assert (found.identity, found.address) == ("10.0.0.5:80", "http://10.0.0.5")

    def test_recognises_an_open_installation(self):
        assert signatures.prusalink(HOST, 80, answer({"text": "PrusaLink 0.8.1"}))

    @pytest.mark.parametrize(
        "challenge",
        [
            pytest.param('Basic realm="Printer API"', id="other-scheme"),
            pytest.param('Digest realm="router"', id="other-realm"),
        ],
    )
    def test_ignores_another_login(self, challenge):
        refused = answer({}, 401, www_authenticate=challenge)

        assert signatures.prusalink(HOST, 80, refused) is None


class TestOctoprint:
    def test_recognises_an_open_installation(self):
        found = signatures.octoprint_version(
            HOST, 5000, answer({"text": "OctoPrint 1.11.2"})
        )

        assert found is not None
        assert found.address == "http://10.0.0.5:5000"

    def test_ignores_moonraker_posing_as_octoprint(self):
        posing = answer({"text": "OctoPrint (Moonraker v0.9.3)"})

        assert signatures.octoprint_version(HOST, 80, posing) is None

    def test_recognises_the_public_key_probe(self):
        found = signatures.octoprint_appkeys(HOST, 80, Answer(204, {}, b""))

        assert found is not None
        assert found.provider_id is ProviderId.OCTOPRINT

    def test_ignores_a_server_that_answers_every_path(self):
        assert signatures.octoprint_appkeys(HOST, 80, answer({})) is None


class TestMoonraker:
    def test_recognises_server_information(self):
        info = {"result": {"klippy_connected": False, "components": []}}

        found = signatures.moonraker(HOST, 7125, answer(info))

        assert found is not None
        assert found.address == "http://10.0.0.5:7125"

    def test_recognises_its_refusal_to_a_stranger(self):
        refusal = {"error": {"code": 401, "message": "Unauthorized", "traceback": ""}}

        assert signatures.moonraker(HOST, 7125, answer(refusal, 401))

    @pytest.mark.parametrize(
        ("document", "name"),
        [
            pytest.param({"result": {"hostname": "voron"}}, "voron", id="named"),
            pytest.param({"result": {"hostname": "a\u202eb"}}, None, id="bidi"),
            pytest.param({"result": {"hostname": "x" * 121}}, None, id="over-max"),
            pytest.param({"error": {}}, None, id="klipper-off"),
        ],
    )
    def test_reads_a_showable_machine_name(self, document, name):
        assert signatures.moonraker_hostname(answer(document)) == name


class TestUltimaker:
    def test_recognises_the_printer_resource(self):
        found = signatures.ultimaker(
            HOST, 80, answer({"status": "idle", "bed": {}, "heads": []})
        )

        assert found is not None
        assert found.provider_id is ProviderId.ULTIMAKER

    def test_ignores_another_api_on_the_same_path(self):
        other = answer({"status": "idle", "bed": "king", "heads": 2})

        assert signatures.ultimaker(HOST, 80, other) is None


class TestCreality:
    def test_recognises_the_unsolicited_status(self):
        found = signatures.creality(
            HOST, 9999, json.dumps({"model": "K1C", "state": 0, "hostname": "K1C-01"})
        )

        assert found is not None
        assert found.address == "ws://10.0.0.5:9999"
        assert (found.name, found.model) == ("K1C-01", "K1C")

    @pytest.mark.parametrize(
        "frame",
        [
            pytest.param('{"connectionCount": 1}', id="greeting"),
            pytest.param('{"model": "thermostat"}', id="no-printer-reading"),
            pytest.param('{"model": 4, "state": 0}', id="model-not-text"),
        ],
    )
    def test_ignores_other_frames(self, frame):
        assert signatures.creality(HOST, 9999, frame) is None


class TestHostileAnswers:
    @pytest.mark.parametrize("body", HOSTILE)
    @pytest.mark.parametrize("status", [200, 401])
    @pytest.mark.parametrize(
        "read",
        [
            signatures.prusalink,
            signatures.octoprint_version,
            signatures.octoprint_appkeys,
            signatures.moonraker,
            signatures.ultimaker,
        ],
        ids=lambda read: read.__name__,
    )
    def test_reports_nothing(self, read, status, body):
        assert read(HOST, 80, Answer(status, {}, body)) is None
