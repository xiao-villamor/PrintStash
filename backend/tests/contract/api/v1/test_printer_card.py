"""Memory card of a Bambu printer, over HTTP.

The card holds files PrintStash did not put there, so reading, saving and deleting
them needs the printer's admin role and a deletion carries the tag of the listing it
was decided on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest
from printstash_core.printers.bambu import BambuClient
from sqlmodel import select

from app.api.v1 import printer_card
from app.db.models import (
    Job,
    JobKind,
    PrinterFile,
    PrinterProvider,
    PrinterRole,
    PrintTimelapse,
    User,
)
from tests.factories import build_printer
from tests.fakes.bambu_card import Quirk
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

VIDEO = "video_1.mp4"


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
        ("method", "path", "asked"),
        [
            pytest.param("GET", "card/timelapse", "list_folder", id="list"),
            pytest.param(
                "DELETE",
                f"card/timelapse?name={VIDEO}",
                "delete_from_folder",
                id="delete",
            ),
            pytest.param(
                "GET",
                f"card/timelapse/content?name={VIDEO}",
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
            headers={**auth_headers, "If-Match": "stale"},
        )

        assert idle == [True]


@pytest.fixture
def attempt(db_session, printer):
    from app.db.models import PrintJobState
    from tests.factories import build_file, build_model
    from tests.factories.printers import build_print_job

    return build_print_job(
        db_session,
        build_file(db_session, build_model(db_session)),
        printer=printer,
        state=PrintJobState.COMPLETED,
    )


class TestPrintTimelapses:
    def test_operator_cannot_read_saved_recording(self, client, printer, operator):
        response = client.get(
            f"/api/v1/printers/{printer.id}/jobs/1/timelapse", headers=operator
        )
        assert response.status_code == 403

    def test_refuses_a_second_selection(
        self, client, printer, attempt, auth_headers, emulated
    ):
        base = f"/api/v1/printers/{printer.id}"
        path = f"{base}/jobs/{attempt.id}/timelapse"
        [file] = client.get(f"{base}/card/timelapse", headers=auth_headers).json()
        assert client.post(path, json=file, headers=auth_headers).status_code == 202
        assert client.post(path, json=file, headers=auth_headers).status_code == 409

    def test_rejects_an_oversize_recording(
        self, client, printer, attempt, auth_headers
    ):
        path = f"/api/v1/printers/{printer.id}/jobs/{attempt.id}/timelapse"
        file = {
            "name": VIDEO,
            "size_bytes": 512 * 1024 * 1024 + 1,
            "delete_etag": '"' + "a" * 64 + '"',
        }
        assert client.post(path, json=file, headers=auth_headers).status_code == 413

    def test_recording_is_scoped_to_its_printer(
        self, client, attempt, auth_headers, db_session
    ):
        other = build_printer(
            db_session, name="Another", provider=PrinterProvider.BAMBU_LAN
        )
        path = f"/api/v1/printers/{other.id}/jobs/{attempt.id}/timelapse"
        assert client.get(path, headers=auth_headers).status_code == 404

    def test_refuses_a_path_as_the_name_of_a_recording(
        self, client, printer, attempt, auth_headers
    ):
        response = client.post(
            f"/api/v1/printers/{printer.id}/jobs/{attempt.id}/timelapse",
            json={
                "name": "../video_1.mp4",
                "size_bytes": 6,
                "delete_etag": '"' + "a" * 64 + '"',
            },
            headers=auth_headers,
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "invalid_timelapse"


class TestSaveRecording:
    """A recording is kept whole or not at all, however the copy goes."""

    @pytest.fixture
    def path(self, printer, attempt) -> str:
        return f"/api/v1/printers/{printer.id}/jobs/{attempt.id}/timelapse"

    @pytest.fixture
    def select_video(
        self, client, printer, path, auth_headers, emulated, local_storage
    ) -> Callable[[], str]:
        def run() -> str:
            card = f"/api/v1/printers/{printer.id}/card/timelapse"
            [file] = client.get(card, headers=auth_headers).json()
            chosen = client.post(path, json=file, headers=auth_headers)
            assert chosen.status_code == 202, chosen.text
            return client.get(path, headers=auth_headers).json()["token"]

        return run

    @pytest.fixture
    def outcome(self, client, path, auth_headers, work_engine) -> Callable[[], str]:
        def run() -> str:
            work_engine.drain()
            return client.get(path, headers=auth_headers).json()["state"]

        return run

    def test_waits_for_the_copy_before_removing_it(
        self, client, path, auth_headers, select_video, outcome
    ):
        saved = f"{path}/{select_video()}"
        early = client.delete(saved, headers=auth_headers)
        assert (early.status_code, early.json()["detail"]) == (409, "edit_conflict")

        assert outcome() == "ready"

        assert client.get(saved, headers=auth_headers).content == b"frames"
        assert client.delete(saved, headers=auth_headers).status_code == 204
        assert client.get(path, headers=auth_headers).json() is None

    @pytest.mark.parametrize("quirk", [Quirk.FALSE_FAILURE, Quirk.CONFIRMATION_LOST])
    def test_never_saves_an_unconfirmed_download(
        self, client, path, auth_headers, select_video, outcome, emulated, quirk
    ):
        token = select_video()
        emulated.card.quirks = {quirk}

        assert outcome() == "failed"
        assert client.get(f"{path}/{token}", headers=auth_headers).status_code == 404
        assert emulated.card.files[f"timelapse/{VIDEO}"] == b"frames"

    @pytest.mark.parametrize("received", [b"fram", b"frames and more"])
    def test_a_copy_of_another_length_fails(
        self, client, path, auth_headers, select_video, outcome, monkeypatch, received
    ):
        open_file = BambuClient.open_file

        async def altered(self, folder, name):
            opened = await open_file(self, folder, name)
            return replace(opened, chunks=iter([received]))

        monkeypatch.setattr(BambuClient, "open_file", altered)
        token = select_video()

        assert outcome() == "failed"
        assert client.get(f"{path}/{token}", headers=auth_headers).status_code == 404
        removed = client.delete(f"{path}/{token}", headers=auth_headers)
        assert removed.status_code == 204

    def test_a_recording_replaced_on_the_card_is_not_saved(
        self, select_video, outcome, emulated
    ):
        select_video()
        emulated.card.files[f"timelapse/{VIDEO}"] = b"another recording"

        assert outcome() == "failed"

    def test_stops_for_somebody_who_lost_their_account(
        self, client, path, auth_headers, select_video, work_engine, db_session
    ):
        select_video()
        video = db_session.exec(select(PrintTimelapse)).one()
        db_session.get_one(User, video.requested_by).is_active = False
        db_session.commit()

        work_engine.drain()

        db_session.refresh(video)
        assert (video.failed, video.sha256) == (True, None)

    def test_a_cancelled_copy_saves_nothing(
        self, client, path, auth_headers, select_video, db_session, monkeypatch, outcome
    ):
        token = select_video()
        kind = select(Job.id).where(Job.kind == JobKind.PRINTING_TIMELAPSE)
        job = db_session.exec(kind).one()
        open_file = BambuClient.open_file

        async def cancelled(self, folder, name):
            opened = await open_file(self, folder, name)

            def chunks():
                yield from opened.chunks
                video = db_session.exec(select(PrintTimelapse)).one()
                video.failed = True
                db_session.commit()

            return replace(opened, chunks=chunks())

        monkeypatch.setattr(BambuClient, "open_file", cancelled)

        assert job and outcome() == "failed"
        assert client.get(f"{path}/{token}", headers=auth_headers).status_code == 404
