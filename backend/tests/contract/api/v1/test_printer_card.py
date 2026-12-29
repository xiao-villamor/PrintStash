"""Light, speed and memory card of a Bambu printer, over HTTP.

A command that was never sent answers 409 and one that may have arrived answers
502, because only the first is safe to try again. The card holds files PrintStash
did not put there, so reading, saving and deleting them needs the printer's admin
role and a deletion carries the tag of the listing it was decided on.
"""

from __future__ import annotations

import pytest
from printstash_core.printers.bambu import BambuClient

from app.api.v1 import printer_card
from app.db.models import PrinterFile, PrinterProvider, PrinterRole
from tests.factories import build_printer
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

SIGNED_COMMANDS_ONLY = "20000000"
VIDEO = "video_1.mp4"


def _status(**fields):
    return {"print": {"command": "push_status", "msg": 0, **fields}}


def _bambu_row(db_session):
    return build_printer(
        db_session,
        name="Bambu",
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


@pytest.fixture
def printer(db_session):
    return _bambu_row(db_session)


@pytest.fixture
def emulated(tmp_path, monkeypatch):
    with emulated_printer(monkeypatch, tmp_path) as bambu:
        bambu.card.folders |= {"timelapse"}
        bambu.card.files = {
            f"timelapse/{VIDEO}": b"frames",
            "cache/part.gcode.3mf": b"project",
        }
        yield bambu


@pytest.fixture
def operator(db_session, printer):
    """May control this printer and nothing more."""
    headers = user_headers(db_session, "operator")
    grant_printer(db_session, "operator", printer, PrinterRole.CONTROL)
    return headers


@pytest.fixture
def cached(db_session, printer):
    row = PrinterFile(
        printer_id=printer.id,
        remote_filename="part.gcode.3mf",
        matched_by="external",
    )
    db_session.add(row)
    db_session.commit()
    return row


class TestSetLight:
    def test_turns_the_light_on_with_the_control_role(
        self, client, operator, printer, emulated
    ):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/light", json={"on": True}, headers=operator
        )

        assert reply.status_code == 200, reply.text
        assert emulated.panel.light is True

    def test_refuses_a_viewer(self, client, db_session, printer, emulated):
        viewer = user_headers(db_session, "viewer")
        grant_printer(db_session, "viewer", printer, PrinterRole.VIEW)

        reply = client.post(
            f"/api/v1/printers/{printer.id}/light", json={"on": True}, headers=viewer
        )

        assert reply.status_code == 403
        assert emulated.wires == []

    @pytest.mark.parametrize(
        ("report", "refusal"),
        [
            (
                _status(lights_report=[{"node": "chamber_light", "mode": "off"}]),
                "bambu_state_unknown",
            ),
            (
                _status(gcode_state="IDLE", fun=SIGNED_COMMANDS_ONLY),
                "bambu_developer_mode_off",
            ),
            (_status(gcode_state="IDLE"), "bambu_light_not_reported"),
        ],
    )
    def test_sends_nothing_the_report_does_not_allow(
        self, client, auth_headers, printer, tmp_path, monkeypatch, report, refusal
    ):
        with emulated_printer(monkeypatch, tmp_path, pushall_report=report) as bambu:
            reply = client.post(
                f"/api/v1/printers/{printer.id}/light",
                json={"on": True},
                headers=auth_headers,
            )

        assert (reply.status_code, reply.json()["detail"]) == (409, refusal)
        assert bambu.sent("system") == []

    def test_refuses_another_kind_of_printer(self, client, auth_headers, db_session):
        other = build_printer(db_session, name="Ender")

        reply = client.post(
            f"/api/v1/printers/{other.id}/light",
            json={"on": True},
            headers=auth_headers,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "operation_not_supported_for_provider",
        )


class TestSetSpeedProfile:
    def test_changes_the_speed_of_a_print(self, client, operator, printer, emulated):
        emulated.sim.start("part.gcode")

        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "silent"},
            headers=operator,
        )

        assert reply.status_code == 200, reply.text
        assert emulated.panel.speed_level == 1

    def test_refuses_an_idle_printer(self, client, operator, printer, emulated):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "sport"},
            headers=operator,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            409,
            "bambu_not_printing",
        )
        assert emulated.sent("print") == []

    def test_reports_a_command_that_may_have_arrived(
        self, client, operator, printer, tmp_path, monkeypatch
    ):
        with emulated_printer(monkeypatch, tmp_path, acknowledge_only=True) as bambu:
            bambu.sim.start("part.gcode")
            reply = client.post(
                f"/api/v1/printers/{printer.id}/speed-profile",
                json={"profile": "sport"},
                headers=operator,
            )

        assert (reply.status_code, reply.json()["detail"]) == (
            502,
            "bambu_command_outcome_unknown",
        )
        assert len(bambu.sent("print")) == 1

    def test_refuses_a_profile_that_does_not_exist(self, client, operator, printer):
        reply = client.post(
            f"/api/v1/printers/{printer.id}/speed-profile",
            json={"profile": "warp"},
            headers=operator,
        )

        assert reply.status_code == 422


class TestListCardFolder:
    def test_lists_the_videos_with_their_deletion_tag(
        self, client, auth_headers, printer, emulated
    ):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse", headers=auth_headers
        )

        assert reply.status_code == 200, reply.text
        [listed] = reply.json()
        assert (listed["name"], listed["size_bytes"]) == (VIDEO, 6)
        assert listed["delete_etag"].startswith('"')

    def test_lists_no_more_files_than_asked(
        self, client, auth_headers, printer, emulated
    ):
        emulated.card.files["timelapse/video_2.mp4"] = b"second"

        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse?limit=1",
            headers=auth_headers,
        )

        assert reply.status_code == 200, reply.text
        assert len(reply.json()) == 1

    def test_needs_the_admin_role(self, client, operator, printer, emulated):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse", headers=operator
        )

        assert reply.status_code == 403
        assert emulated.card.commands == []

    @pytest.mark.parametrize("folder", ["cache", "logs", "..%2Fcache"])
    def test_offers_no_other_folder(
        self, client, auth_headers, printer, emulated, folder
    ):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/{folder}", headers=auth_headers
        )

        assert reply.status_code in {404, 422}
        assert emulated.card.commands == []

    def test_says_why_the_card_cannot_be_read(
        self, client, auth_headers, printer, emulated
    ):
        emulated.card.access_code = "87654321"

        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse", headers=auth_headers
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            502,
            "bambu_ftps_authentication_failed",
        )


class TestDeleteCardFile:
    @pytest.fixture
    def tag(self, client, auth_headers, printer, emulated):
        listed = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse", headers=auth_headers
        )
        return listed.json()[0]["delete_etag"]

    @pytest.fixture
    def delete(self, client, auth_headers, printer):
        def request(name=VIDEO, **headers):
            return client.delete(
                f"/api/v1/printers/{printer.id}/card/timelapse",
                params={"name": name},
                headers={**auth_headers, **headers},
            )

        return request

    def test_deletes_the_listed_file(self, delete, tag, emulated):
        reply = delete(**{"If-Match": tag})

        assert reply.status_code == 204, reply.text
        assert list(emulated.card.files) == ["cache/part.gcode.3mf"]

    def test_requires_the_tag(self, delete, emulated):
        reply = delete()

        assert (reply.status_code, reply.json()["detail"]) == (
            428,
            "edit_precondition_required",
        )
        assert emulated.card.commands == []

    def test_keeps_a_file_that_changed_since(self, delete, tag, emulated):
        emulated.card.files[f"timelapse/{VIDEO}"] = b"another video"

        reply = delete(**{"If-Match": tag})

        assert (reply.status_code, reply.json()["detail"]) == (412, "edit_conflict")
        assert emulated.card.asked("DELE") == []

    def test_keeps_the_file_while_the_printer_prints(self, delete, tag, emulated):
        emulated.sim.start("part.gcode")

        reply = delete(**{"If-Match": tag})

        assert (reply.status_code, reply.json()["detail"]) == (409, "bambu_printing")
        assert emulated.card.asked("DELE") == []

    def test_refuses_a_path_as_a_name(self, delete, tag, emulated):
        reply = delete("../cache/part.gcode.3mf", **{"If-Match": tag})

        assert (reply.status_code, reply.json()["detail"]) == (
            422,
            "bambu_ftps_path_invalid",
        )
        assert emulated.card.asked("DELE") == []


class TestDownloadCardFile:
    def test_sends_the_file_as_an_attachment(
        self, client, auth_headers, printer, emulated
    ):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse/content",
            params={"name": VIDEO},
            headers=auth_headers,
        )

        assert (reply.status_code, reply.content) == (200, b"frames")
        assert VIDEO in reply.headers["content-disposition"]
        assert reply.headers["content-length"] == "6"

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_answers_404_for_an_absent_file(
        self, client, auth_headers, printer, emulated
    ):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/card/timelapse/content",
            params={"name": "gone.mp4"},
            headers=auth_headers,
        )

        assert (reply.status_code, reply.json()["detail"]) == (
            404,
            "bambu_ftps_not_found",
        )


class TestDownloadPrinterFile:
    def test_sends_a_print_of_the_inventory(
        self, client, auth_headers, printer, emulated, cached
    ):
        reply = client.get(
            f"/api/v1/printers/{printer.id}/files/{cached.id}/content",
            headers=auth_headers,
        )

        assert (reply.status_code, reply.content) == (200, b"project")

    def test_answers_404_for_the_file_of_another_printer(
        self, client, auth_headers, db_session, printer, emulated, cached
    ):
        other = _bambu_row(db_session)

        reply = client.get(
            f"/api/v1/printers/{other.id}/files/{cached.id}/content",
            headers=auth_headers,
        )

        assert reply.status_code == 404
        assert emulated.card.commands == []


class TestDeletePrinterFile:
    def test_a_refusal_is_no_error_of_the_printer(
        self, client, auth_headers, db_session, printer, emulated, cached
    ):
        emulated.sim.start("part.gcode")
        shown = client.get(
            f"/api/v1/printers/{printer.id}/files", headers=auth_headers
        ).json()

        reply = client.delete(
            f"/api/v1/printers/{printer.id}/files/{cached.id}",
            headers={**auth_headers, "If-Match": shown[0]["delete_etag"]},
        )

        assert (reply.status_code, reply.json()["detail"]) == (409, "bambu_printing")
        assert "cache/part.gcode.3mf" in emulated.card.files
        db_session.refresh(printer)
        assert printer.last_error is None


class TestDatabaseConnection:
    @pytest.mark.parametrize(
        ("method", "path", "body", "asked"),
        [
            pytest.param("POST", "light", {"on": True}, "set_light", id="light"),
            pytest.param(
                "POST", "speed-profile", {"profile": "sport"}, "set_speed", id="speed"
            ),
            pytest.param("GET", "card/timelapse", None, "list_folder", id="list"),
            pytest.param(
                "DELETE",
                f"card/timelapse?name={VIDEO}",
                None,
                "delete_from_folder",
                id="delete",
            ),
            pytest.param(
                "GET",
                f"card/timelapse/content?name={VIDEO}",
                None,
                "open_file",
                id="download",
            ),
        ],
    )
    def test_holds_no_database_connection_while_the_printer_answers(
        self,
        client,
        auth_headers,
        printer,
        emulated,
        monkeypatch,
        method,
        path,
        body,
        asked,
    ):
        sessions, idle = [], []
        find = printer_card.get_or_404
        ask = getattr(BambuClient, asked)

        def remember(session, *args):
            sessions.append(session)
            return find(session, *args)

        async def observe(bambu, *args, **kwargs):
            idle.append(not sessions[-1].in_transaction())
            return await ask(bambu, *args, **kwargs)

        monkeypatch.setattr(printer_card, "get_or_404", remember)
        monkeypatch.setattr(BambuClient, asked, observe)
        client.request(
            method,
            f"/api/v1/printers/{printer.id}/{path}",
            json=body,
            headers={**auth_headers, "If-Match": "stale"},
        )

        assert idle == [True]
