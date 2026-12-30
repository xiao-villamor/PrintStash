"""Send a file to a Bambu printer without Developer Mode, over HTTP.

The file goes over the real FTPS client to an emulated memory card. A failed
transfer must say what happened and leave nothing that looks like a sent file.
"""

from __future__ import annotations

import pytest
from sqlmodel import select

from app.db.models import (
    CollectionRole,
    FileType,
    PrinterProvider,
    PrinterRole,
    User,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_collection, build_file, build_model, build_printer
from tests.factories.identity import grant_collection_role
from tests.fakes.bambu_card import Quirk
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.fixtures.three_mf_projects import build_sliced_project
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

SIGNED_COMMANDS_ONLY = "20000000"
PROJECT = build_sliced_project()


@pytest.fixture
def printer(db_session):
    return build_printer(
        db_session,
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


@pytest.fixture
def emulated(tmp_path, monkeypatch):
    with emulated_printer(monkeypatch, tmp_path) as bambu:
        bambu.panel.functions = SIGNED_COMMANDS_ONLY
        yield bambu


@pytest.fixture
def folder(db_session):
    return build_collection(db_session)


@pytest.fixture
def send(client, auth_headers, db_session, printer, folder):
    """Send one plate of a sliced project without starting it."""
    project = build_file(
        db_session,
        build_model(db_session, "Cube", collection=folder),
        filename="My cube.gcode.3mf",
        file_type=FileType.GCODE,
    )
    get_backend().write_bytes(PROJECT, project.path)

    def request(headers=auth_headers, plate=1):
        return client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": project.id, "plate_index": plate},
            headers=headers,
        )

    return request


class TestSendOnly:
    def test_replaces_the_file_it_sent_before(self, send, emulated):
        assert [send().status_code, send().status_code] == [200, 200]

        assert list(emulated.card.files.values()) == [PROJECT]
        assert emulated.sent("print") == []

    def test_keeps_each_plate_as_a_file_of_its_own(self, send, emulated):
        names = {send(plate=plate).json()["remote_filename"] for plate in (1, 2)}

        assert {f"cache/{name}" for name in names} == set(emulated.card.files)
        assert len(names) == 2

    @pytest.mark.parametrize(
        ("quirk", "code"),
        [
            pytest.param(Quirk.FULL, "bambu_ftps_storage_full", id="full"),
            pytest.param(
                Quirk.NO_DRIVE, "bambu_ftps_storage_unavailable", id="no-drive"
            ),
        ],
    )
    def test_says_why_the_card_took_nothing(
        self, client, auth_headers, send, printer, emulated, quirk, code
    ):
        emulated.card.quirks = {quirk}

        refused = send()

        assert (refused.status_code, refused.json()["detail"]) == (502, code)
        assert emulated.card.files == {}
        [job] = client.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=auth_headers
        ).json()
        assert (job["state"], job["error"]) == ("failed", code)

    def test_a_connection_lost_halfway_leaves_no_file_to_start(self, send, emulated):
        emulated.card.quirks = {Quirk.CUT_UPLOAD}

        cut = send()

        assert cut.status_code == 502
        assert cut.json()["detail"] in {
            "bambu_ftps_connection_reset",
            "bambu_ftps_eof",
            "bambu_ftps_tls_error",
            "bambu_ftps_transport_error",
        }
        assert emulated.card.files == {}

        emulated.card.quirks = set()
        assert send().status_code == 200
        assert list(emulated.card.files.values()) == [PROJECT]

    @pytest.mark.parametrize(
        ("on_printer", "in_folder", "status"),
        [
            pytest.param(PrinterRole.PRINT, CollectionRole.EDIT, 200, id="may-send"),
            pytest.param(PrinterRole.VIEW, CollectionRole.EDIT, 403, id="only-watches"),
            pytest.param(PrinterRole.PRINT, CollectionRole.VIEW, 403, id="only-reads"),
            pytest.param(None, CollectionRole.EDIT, 403, id="no-printer"),
        ],
    )
    def test_needs_the_roles_that_send_files_today(
        self,
        send,
        db_session,
        printer,
        folder,
        emulated,
        on_printer,
        in_folder,
        status,
    ):
        headers = user_headers(db_session, "somebody")
        if on_printer is not None:
            grant_printer(db_session, "somebody", printer, on_printer)
        somebody = db_session.exec(select(User).where(User.username == "somebody"))
        grant_collection_role(db_session, somebody.one(), folder, in_folder)

        assert send(headers).status_code == status
        assert len(emulated.card.files) == (1 if status == 200 else 0)
