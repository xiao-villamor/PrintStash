"""What is on the printer's own storage, and starting a print from it.

The printer holds files PrintStash did not put there, and PrintStash holds files the
printer has never seen. This surface reconciles the two: it lists what is really on the
machine, matches those names back to library revisions where it can, and starts one.

Starting a print is the sharpest edge here, because the failure modes are all "the printer
disagrees": the file was deleted between listing and starting, the machine is already
printing, or the operator has not released it. Each answers with its own code, because the
operator's next action is different in each case.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from functools import partial
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    CollectionRole,
    File,
    FileType,
    MaterialSource,
    Model,
    OperatorGateState,
    Printer,
    PrinterDispatchLease,
    PrinterFile,
    PrinterPermission,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
    WorkFence,
)
from app.modules.printing import moonraker, printer_files, printer_provider
from app.modules.printing.printer_files import upsert_printer_file
from app.modules.printing.printer_provider import MoonrakerProvider, ProviderError
from app.modules.work import fences
from tests.factories import (
    build_collection,
    build_file,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    build_printer_file,
    grant_collection_role,
    grant_printer_role,
)
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers


class TestPrinterFiles:
    @pytest.mark.parametrize(
        "provider", [PrinterProvider.MOONRAKER, PrinterProvider.OCTOPRINT]
    )
    @pytest.mark.parametrize(
        "selected", [" part.gcode", "part.gcode ", "one part.gcode"]
    )
    def test_deletes_only_the_exact_listed_path(
        self, client, auth_headers, db_session, monkeypatch, provider, selected
    ):
        octoprint = provider == PrinterProvider.OCTOPRINT
        prefix = "/api/files/local/" if octoprint else "/server/files/gcodes/"
        entries = [{"path": name, "size": 20} for name in ("part.gcode", selected)]
        deletes = []

        def respond(request):
            if request.method == "DELETE":
                deletes.append(request.url.raw_path)
                return httpx.Response(200, json={"result": "ok"})
            listed = entries[:1] if deletes else entries
            return httpx.Response(
                200, json={"files" if octoprint else "result": listed}
            )

        transport = httpx.MockTransport(respond)
        if octoprint:
            printer = build_printer(
                db_session,
                provider=provider,
                octoprint_url="http://10.0.0.1",
                octoprint_api_key="test-key",
            )
            monkeypatch.setattr(
                printer_provider,
                "OctoPrintClient",
                partial(printer_provider.OctoPrintClient, transport=transport),
            )
        else:
            printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
            http = httpx.AsyncClient(transport=transport)
            monkeypatch.setattr(moonraker, "get_http_client", lambda: http)

        path = f"/api/v1/printers/{printer.id}/files"
        sync = client.post(f"{path}/sync", headers=auth_headers)
        assert sync.status_code == 200
        files = {row["remote_filename"]: row for row in sync.json()}
        assert set(files) == {"part.gcode", selected}
        target = files[selected]
        deleted = client.delete(
            f"{path}/{target['id']}",
            headers={**auth_headers, "If-Match": target["delete_etag"]},
        )
        assert deleted.status_code == 200, deleted.text
        assert deletes == [(prefix + selected.replace(" ", "%20")).encode()]
        (remaining,) = deleted.json()
        assert remaining["id"] == files["part.gcode"]["id"]
        assert remaining["remote_filename"] == "part.gcode"

    def test_only_local_octoprint_files_can_be_selected(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = self._inventory_printer(
            db_session,
            monkeypatch,
            PrinterProvider.OCTOPRINT,
            iter(
                [
                    {
                        "files": [
                            {"path": "part.gcode", "size": 3, "origin": "sdcard"},
                            {"path": "part.gcode", "size": 5, "origin": "local"},
                            {"path": "card.gcode", "origin": "sdcard"},
                        ]
                    }
                ]
            ),
        )
        path = f"/api/v1/printers/{printer.id}/files"
        result = client.post(f"{path}/sync", headers=auth_headers)
        assert result.status_code == 200
        (row,) = client.get(path, headers=auth_headers).json()
        assert (row["remote_filename"], row["size_bytes"]) == ("part.gcode", 5)

    @pytest.mark.parametrize("change_provider", [False, True])
    def test_rejects_delete_after_connection_change(
        self, client, auth_headers, db_session, monkeypatch, change_provider
    ):
        printer = build_printer(
            db_session,
            provider=PrinterProvider.PRUSALINK
            if change_provider
            else PrinterProvider.MOONRAKER,
            prusalink_url="http://10.0.0.1" if change_provider else None,
            moonraker_url="http://10.0.0.1:7125",
        )
        build_printer_file(
            db_session,
            printer,
            remote_filename="/usb/part.gcode" if change_provider else "part.gcode",
        )
        path = f"/api/v1/printers/{printer.id}"
        (selected,) = client.get(f"{path}/files", headers=auth_headers).json()
        sent = AsyncMock(return_value={})
        monkeypatch.setattr(MoonrakerProvider, "delete_file", sent)
        monkeypatch.setattr(MoonrakerProvider, "list_files", AsyncMock(return_value=[]))
        update = client.patch(
            path,
            headers=auth_headers,
            json={"provider": "moonraker", "moonraker_url": "http://10.0.0.2:7125"},
        )
        assert update.status_code == 200, update.text
        response = client.delete(
            f"{path}/files/{selected['id']}",
            headers={**auth_headers, "If-Match": selected["delete_etag"]},
        )
        sent.assert_not_awaited()
        assert response.status_code == 404
        assert client.get(f"{path}/files", headers=auth_headers).json() == []

    def test_rechecks_deletion_after_discovering_the_volume(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(
            db_session,
            provider=PrinterProvider.PRUSALINK,
            prusalink_url="http://10.0.0.1",
        )
        pid = printer.id
        build_printer_file(
            db_session, printer, remote_filename="/usb/part.gcode", size_bytes=12
        )
        requests = []
        engine = db_session.get_bind()

        def respond(request):
            requests.append((request.method, request.url.path))
            if request.url.path == "/api/v1/storage":
                with Session(engine) as writer:
                    upsert_printer_file(
                        writer,
                        printer_id=pid,
                        remote_filename="part.gcode",
                        storage_root="usb",
                        size_bytes=98,
                        matched_by="upload_history",
                    )
                return httpx.Response(
                    200, json={"storage_list": [{"path": "/usb", "available": True}]}
                )
            return httpx.Response(204)

        monkeypatch.setattr(
            printer_provider,
            "PrusaLinkClient",
            partial(
                printer_provider.PrusaLinkClient, transport=httpx.MockTransport(respond)
            ),
        )
        path = f"/api/v1/printers/{pid}/files"
        (original,) = client.get(path, headers=auth_headers).json()
        response = client.delete(
            f"{path}/{original['id']}",
            headers={**auth_headers, "If-Match": original["delete_etag"]},
        )
        assert requests == [("GET", "/api/v1/storage")]
        assert response.status_code == 409
        (current,) = client.get(path, headers=auth_headers).json()
        assert current["size_bytes"] == 98
        assert current["delete_etag"] != original["delete_etag"]
        with Session(engine) as reader:
            assert reader.exec(select(WorkFence)).all() == []

    @pytest.mark.parametrize("replacement", ["other.gcode", "original.gcode"])
    def test_rejects_a_recycled_file_selection(
        self, client, auth_headers, db_session, monkeypatch, replacement
    ):
        printer = build_printer(db_session)
        path = f"/api/v1/printers/{printer.id}/files"
        inventories = iter(
            [
                [{"path": "original.gcode", "size": 20}],
                [],
                [{"path": replacement, "size": 20}],
                [],
            ]
        )
        sent = AsyncMock(return_value={})
        monkeypatch.setattr(MoonrakerProvider, "delete_file", sent)
        monkeypatch.setattr(
            MoonrakerProvider, "list_files", AsyncMock(side_effect=inventories)
        )

        def sync():
            response = client.post(f"{path}/sync", headers=auth_headers)
            assert response.status_code == 200
            return response.json()

        (first,) = sync()
        assert sync() == []
        (second,) = sync()
        assert second["id"] == first["id"]
        target = f"{path}/{first['id']}"
        stale = client.delete(
            target,
            headers={**auth_headers, "If-Match": first["delete_etag"]},
        )
        assert stale.status_code == 412, stale.text
        sent.assert_not_awaited()
        assert client.get(path, headers=auth_headers).json() == [second]
        assert first["delete_etag"] != second["delete_etag"]
        current = client.delete(
            target, headers={**auth_headers, "If-Match": second["delete_etag"]}
        )
        assert current.status_code == 200
        assert current.json() == []
        sent.assert_awaited_once_with(replacement)

    @pytest.mark.parametrize(
        ("tag", "expected"), [(None, 428), ("*", 412), ('W/"old"', 412)]
    )
    def test_requires_a_specific_deletion_tag(
        self, client, auth_headers, db_session, monkeypatch, tag, expected
    ):
        printer = build_printer(db_session)
        row = build_printer_file(db_session, printer, remote_filename="part.gcode")
        target = f"/api/v1/printers/{printer.id}/files/{row.id}"
        sent = AsyncMock(return_value={})
        refresh = AsyncMock(return_value=[])
        monkeypatch.setattr(MoonrakerProvider, "delete_file", sent)
        monkeypatch.setattr(MoonrakerProvider, "list_files", refresh)
        headers = dict(auth_headers)
        if tag is not None:
            headers["If-Match"] = tag
        response = client.delete(target, headers=headers)
        assert response.status_code == expected
        sent.assert_not_awaited()
        refresh.assert_not_awaited()
        with Session(db_session.get_bind()) as reader:
            assert reader.get_one(PrinterFile, row.id).remote_filename == "part.gcode"
            assert not reader.exec(select(WorkFence)).all()

    def test_deletion_is_bound_to_the_listed_storage(
        self, client, auth_headers, db_session, monkeypatch
    ):
        root = "/usb"
        deleted = []

        def respond(request):
            if request.url.path == "/api/v1/storage":
                return httpx.Response(
                    200, json={"storage_list": [{"path": root, "available": True}]}
                )
            if request.method == "DELETE":
                deleted.append(request.url.path)
                return httpx.Response(204)
            assert request.url.path == f"/api/v1/files{root}/"
            files = (
                []
                if deleted
                else [{"name": "cube.gcode", "size": 230, "m_timestamp": 1712345678.5}]
            )
            return httpx.Response(200, json={"children": files})

        monkeypatch.setattr(
            printer_provider,
            "PrusaLinkClient",
            partial(
                printer_provider.PrusaLinkClient, transport=httpx.MockTransport(respond)
            ),
        )
        printer = build_printer(
            db_session,
            provider=PrinterProvider.PRUSALINK,
            prusalink_url="http://10.0.0.1",
            prusalink_auth_mode="api_key",
            prusalink_api_key="test-key",
        )
        path = f"/api/v1/printers/{printer.id}/files"
        initial = client.post(f"{path}/sync", headers=auth_headers)
        assert initial.status_code == 200
        (original,) = client.get(path, headers=auth_headers).json()
        assert initial.json() == [original]
        assert original["remote_filename"] == "cube.gcode"
        root = "/local"
        stale = client.delete(
            f"{path}/{original['id']}",
            headers={
                **auth_headers,
                "If-Match": original["delete_etag"],
            },
        )
        assert not deleted
        assert stale.status_code == 409, stale.text
        assert client.get(path, headers=auth_headers).json() == [original]
        (next_file,) = client.post(f"{path}/sync", headers=auth_headers).json()
        assert next_file["delete_etag"] != original["delete_etag"]
        current = client.delete(
            f"{path}/{next_file['id']}",
            headers={**auth_headers, "If-Match": next_file["delete_etag"]},
        )
        assert current.status_code == 200
        assert current.json() == []
        assert deleted == ["/api/v1/files/local/cube.gcode"]

    def test_requires_sync_for_a_legacy_prusalink_entry(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(
            db_session,
            provider=PrinterProvider.PRUSALINK,
            prusalink_url="http://10.0.0.1",
        )
        build_printer_file(db_session, printer, remote_filename="part.gcode")
        delete = AsyncMock(return_value={})
        listings = AsyncMock(
            side_effect=[[{"storage_root": "usb", "path": "part.gcode"}], []]
        )
        monkeypatch.setattr(printer_provider.PrusaLinkProvider, "delete_file", delete)
        monkeypatch.setattr(printer_provider.PrusaLinkProvider, "list_files", listings)
        path = f"/api/v1/printers/{printer.id}/files"
        (legacy,) = client.get(path, headers=auth_headers).json()
        target = f"{path}/{legacy['id']}"
        refused = client.delete(
            target, headers={**auth_headers, "If-Match": legacy["delete_etag"]}
        )
        assert refused.status_code == 409
        delete.assert_not_awaited()
        listings.assert_not_awaited()
        (current,) = client.post(f"{path}/sync", headers=auth_headers).json()
        assert current["id"] == legacy["id"]
        assert current["delete_etag"] != legacy["delete_etag"]
        response = client.delete(
            target, headers={**auth_headers, "If-Match": current["delete_etag"]}
        )
        assert response.status_code == 200
        assert response.json() == []
        delete.assert_awaited_once()
        assert delete.await_args.args == ("/usb/part.gcode",)

    @pytest.mark.parametrize("status", [202, 206])
    def test_rejects_unfinished_moonraker_lists(
        self, client, auth_headers, db_session, monkeypatch, status
    ):
        _, file = self._setup_file(db_session)
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        known = [
            {"path": "bracket.gcode", "size": 100},
            {"path": "external.gcode", "size": 200},
        ]
        replies = iter([(200, known), (status, []), (200, [])])

        def respond(request):
            assert request.url.path == "/server/files/list"
            code, files = next(replies)
            return httpx.Response(code, json={"result": files})

        http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        monkeypatch.setattr(moonraker, "get_http_client", lambda: http)
        self._check_inventory_recovery(client, auth_headers, db_session, printer, file)

    @pytest.mark.parametrize("operation", ["sync", "delete-error"])
    @pytest.mark.parametrize(
        ("change", "status"),
        [("printer", 409), ("permission", 403), ("account", 403)],
    )
    def test_rechecks_the_inventory_destination(
        self, client, db_session, monkeypatch, change, status, operation
    ):
        headers = user_headers(db_session, "printer-admin")
        printer = build_printer(db_session)
        grant_printer(db_session, "printer-admin", printer, PrinterRole.ADMIN)
        known = build_printer_file(db_session, printer)
        pid = printer.id

        async def change_during_read(_provider, *args):
            with Session(db_session.get_bind()) as writer:
                writer.get_one(Printer, pid).last_error = "current"
                if change == "printer":
                    writer.get_one(Printer, pid).moonraker_url = "http://other.test"
                elif change == "permission":
                    writer.delete(writer.exec(select(PrinterPermission)).one())
                else:
                    user = writer.exec(
                        select(User).where(User.username == "printer-admin")
                    ).one()
                    user.is_active = False
                writer.commit()
            if operation == "delete-error":
                raise ProviderError("obsolete", code="printer_offline")
            return []

        path = f"/api/v1/printers/{pid}/files"
        if operation == "sync":
            monkeypatch.setattr(MoonrakerProvider, "list_files", change_during_read)
            response = client.post(f"{path}/sync", headers=headers)
        else:
            monkeypatch.setattr(MoonrakerProvider, "delete_file", change_during_read)
            response = client.delete(
                f"{path}/{known.id}",
                headers={
                    **headers,
                    "If-Match": printer_files.deletion_etag(known, printer),
                },
            )
        assert response.status_code == status, response.text
        with Session(db_session.get_bind()) as reader:
            assert reader.get_one(PrinterFile, known.id).missing_since is None
            assert reader.get_one(Printer, pid).last_error == "current"
            assert not reader.exec(select(WorkFence)).all()

    def test_rechecks_a_file_before_sending_delete(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(db_session)
        target = build_printer_file(
            db_session, printer, remote_filename="part.gcode", size_bytes=1
        )
        pid, row_id = printer.id, target.id
        sent = AsyncMock(return_value={})
        original = printer_files.refresh_printer_files

        async def upload_before_lock(session, **kwargs):
            with Session(db_session.get_bind()) as writer:
                upsert_printer_file(
                    writer, printer_id=pid, remote_filename="part.gcode", size_bytes=42
                )
            return await original(session, **kwargs)

        monkeypatch.setattr(
            "app.api.v1.printers.refresh_printer_files", upload_before_lock
        )
        monkeypatch.setattr(MoonrakerProvider, "delete_file", sent)
        monkeypatch.setattr(MoonrakerProvider, "list_files", AsyncMock(return_value=[]))
        response = client.delete(
            f"/api/v1/printers/{pid}/files/{row_id}",
            headers={
                **auth_headers,
                "If-Match": printer_files.deletion_etag(target, printer),
            },
        )
        sent.assert_not_awaited()
        assert response.status_code == 409
        with Session(db_session.get_bind()) as reader:
            assert reader.get_one(PrinterFile, row_id).size_bytes == 42
            assert not reader.exec(select(WorkFence)).all()

    @pytest.mark.parametrize(
        "change", ["notes", "destination", "upload", "identical-upload", "observation"]
    )
    def test_confirms_only_the_deleted_file(
        self, client, auth_headers, db_session, monkeypatch, change
    ):
        printer = build_printer(db_session)
        known = build_printer_file(
            db_session, printer, remote_filename="part.gcode", size_bytes=1
        )
        pid, row_id = printer.id, known.id

        async def delete(_provider, name):
            assert name == "part.gcode"
            with Session(db_session.get_bind()) as writer:
                if change in {"upload", "identical-upload"}:
                    current = upsert_printer_file(
                        writer,
                        printer_id=pid,
                        remote_filename=name,
                        size_bytes=42 if change == "upload" else 1,
                        sha256="d" * 64 if change == "upload" else None,
                    )
                    assert current.id == row_id
                elif change == "observation":
                    printer_files.sync_printer_files(
                        writer, printer_id=pid, remote_files=[{"path": name, "size": 1}]
                    )
                elif change == "notes":
                    writer.get_one(Printer, pid).notes = "operator note"
                else:
                    writer.get_one(Printer, pid).moonraker_url = "http://other.test"
                writer.commit()
            return {}

        monkeypatch.setattr(MoonrakerProvider, "delete_file", delete)
        monkeypatch.setattr(
            MoonrakerProvider,
            "list_files",
            AsyncMock(side_effect=ProviderError("unavailable", code="printer_offline")),
        )
        response = client.delete(
            f"/api/v1/printers/{pid}/files/{row_id}",
            headers={
                **auth_headers,
                "If-Match": printer_files.deletion_etag(known, printer),
            },
        )
        assert response.status_code == (409 if change == "destination" else 200)
        with Session(db_session.get_bind()) as reader:
            row = reader.get(PrinterFile, row_id)
            if change in {"notes", "observation"}:
                assert row is None and response.json() == []
                if change == "notes":
                    assert reader.get_one(Printer, pid).notes == "operator note"
            elif change in {"upload", "identical-upload"}:
                expected = (42, "d" * 64) if change == "upload" else (1, None)
                assert (row.size_bytes, row.sha256) == expected
                assert [item["id"] for item in response.json()] == [row_id]
            else:
                assert row.size_bytes == 1
            assert not reader.exec(select(WorkFence)).all()

    @pytest.mark.parametrize(
        ("offset", "status"),
        [
            pytest.param(-1, 200, id="in-time"),
            pytest.param(0, 504, id="out-of-time"),
        ],
    )
    def test_expires_an_inventory_on_the_deadline(
        self, client, auth_headers, db_session, monkeypatch, offset, status
    ):
        pid = build_printer(db_session).id
        now = utcnow()
        monkeypatch.setattr(fences, "utcnow", lambda: now)

        async def wait_for_deadline(_provider):
            nonlocal now
            now += timedelta(seconds=settings.fence_ttl_seconds, microseconds=offset)
            return [{"path": "part.gcode"}]

        monkeypatch.setattr(MoonrakerProvider, "list_files", wait_for_deadline)
        response = client.post(
            f"/api/v1/printers/{pid}/files/sync", headers=auth_headers
        )
        assert response.status_code == status, response.text
        if offset == 0:
            assert response.json()["detail"] == "printer_file_list_timeout"
        with Session(db_session.get_bind()) as reader:
            rows = reader.exec(select(PrinterFile)).all()
            assert [r.remote_filename for r in rows] == (
                ["part.gcode"] if offset < 0 else []
            )
            assert not reader.exec(select(WorkFence)).all()

    def test_rolls_back_inventory_publication(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(db_session)
        known = build_printer_file(
            db_session, printer, remote_filename="old.gcode", size_bytes=1
        )
        path = f"/api/v1/printers/{printer.id}/files/sync"
        files = [{"path": "old.gcode", "size": 2}, {"path": "new.gcode"}]
        monkeypatch.setattr(
            MoonrakerProvider, "list_files", AsyncMock(return_value=files)
        )

        def interrupt(_conn, _cursor, statement, *_args):
            if statement.lower().startswith("insert into printer_files"):
                raise RuntimeError("interrupted inventory publication")

        engine = db_session.get_bind()
        event.listen(engine, "after_cursor_execute", interrupt)
        try:
            with pytest.raises(RuntimeError, match="interrupted inventory publication"):
                client.post(path, headers=auth_headers)
        finally:
            event.remove(engine, "after_cursor_execute", interrupt)
        with Session(engine) as reader:
            assert not reader.exec(select(WorkFence)).all()
            [retained] = reader.exec(select(PrinterFile)).all()
            assert (retained.id, retained.size_bytes) == (known.id, 1)
        response = client.post(path, headers=auth_headers)
        assert response.status_code == 200
        assert [item["remote_filename"] for item in response.json()] == [
            "new.gcode",
            "old.gcode",
        ]

    def test_an_upload_retires_an_older_listing(
        self, client, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(db_session)
        pid = printer.id

        async def upload_during_read(_provider):
            with Session(db_session.get_bind()) as writer:
                upsert_printer_file(
                    writer, printer_id=pid, remote_filename="uploaded.gcode"
                )
            return []

        monkeypatch.setattr(MoonrakerProvider, "list_files", upload_during_read)
        path = f"/api/v1/printers/{pid}/files"
        response = client.post(f"{path}/sync", headers=auth_headers)
        assert response.status_code == 200
        assert [row["remote_filename"] for row in response.json()] == ["uploaded.gcode"]
        assert client.get(path, headers=auth_headers).json() == response.json()

    def test_denies_cached_inventory_after_losing_access_during_delete(
        self, client, db_session, monkeypatch
    ):
        headers = user_headers(db_session, "printer-admin")
        printer = build_printer(db_session)
        grant_printer(db_session, "printer-admin", printer, PrinterRole.ADMIN)
        removed = build_printer_file(db_session, printer, remote_filename="gone.gcode")
        kept = build_printer_file(db_session, printer, remote_filename="private.gcode")
        removed_id, kept_id = removed.id, kept.id

        async def revoke_and_fail(_provider):
            with Session(db_session.get_bind()) as writer:
                writer.delete(writer.exec(select(PrinterPermission)).one())
                writer.commit()
            raise ProviderError("unavailable", code="printer_offline")

        monkeypatch.setattr(
            MoonrakerProvider, "delete_file", AsyncMock(return_value={})
        )
        monkeypatch.setattr(MoonrakerProvider, "list_files", revoke_and_fail)
        response = client.delete(
            f"/api/v1/printers/{printer.id}/files/{removed_id}",
            headers={
                **headers,
                "If-Match": printer_files.deletion_etag(removed, printer),
            },
        )
        assert response.status_code == 403, response.text
        assert "private.gcode" not in response.text
        with Session(db_session.get_bind()) as reader:
            assert reader.get(PrinterFile, removed_id) is None
            assert reader.get_one(PrinterFile, kept_id).missing_since is None
            assert not reader.exec(select(WorkFence)).all()

    def test_an_obsolete_failure_cannot_replace_the_printer_diagnostic(
        self, client, auth_headers, db_session, monkeypatch
    ):
        pid = build_printer(db_session).id

        async def fail_after_upload(_provider):
            with Session(db_session.get_bind()) as writer:
                upsert_printer_file(writer, printer_id=pid, remote_filename="new.gcode")
                writer.get_one(Printer, pid).last_error = "current"
                writer.commit()
            raise ProviderError("obsolete", code="printer_offline")

        monkeypatch.setattr(MoonrakerProvider, "list_files", fail_after_upload)
        response = client.post(
            f"/api/v1/printers/{pid}/files/sync", headers=auth_headers
        )
        assert response.status_code == 502
        with Session(db_session.get_bind()) as reader:
            assert reader.get_one(Printer, pid).last_error == "current"
            assert not reader.exec(select(WorkFence)).all()

    @pytest.mark.asyncio
    async def test_cancelling_a_listing_retires_its_ticket(
        self, app, auth_headers, db_session, monkeypatch
    ):
        printer = build_printer(db_session)
        known = build_printer_file(db_session, printer, remote_filename="kept.gcode")
        path = f"/api/v1/printers/{printer.id}/files/sync"
        started = asyncio.Event()

        async def list_files(_provider):
            if started.is_set():
                return [{"path": "kept.gcode"}]
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(MoonrakerProvider, "list_files", list_files)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=auth_headers,
        ) as client:
            async with asyncio.TaskGroup() as group:
                listing = group.create_task(client.post(path))
                await asyncio.wait_for(started.wait(), timeout=5)
                listing.cancel()
            assert listing.cancelled()
            with Session(db_session.get_bind()) as reader:
                assert not reader.exec(select(WorkFence)).all()
                assert reader.get_one(PrinterFile, known.id).missing_since is None
            retried = await client.post(path)
            assert retried.status_code == 200
            assert [row["id"] for row in retried.json()] == [known.id]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("first", "second", "same_printer"),
        [
            pytest.param([], ["new.gcode"], True, id="late-empty"),
            pytest.param(["old.gcode"], [], True, id="late-file"),
            pytest.param(["old.gcode"], ["new.gcode"], False, id="independent"),
        ],
    )
    async def test_discards_a_late_inventory(
        self, app, auth_headers, db_session, monkeypatch, first, second, same_printer
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        other = (
            printer
            if same_printer
            else build_printer(db_session, moonraker_url="http://10.0.0.2:7125")
        )
        path = f"/api/v1/printers/{printer.id}/files"
        other_path = f"/api/v1/printers/{other.id}/files"
        started, release = asyncio.Event(), asyncio.Event()

        async def respond(request):
            assert request.url.path == "/server/files/list"
            if not started.is_set():
                started.set()
                await release.wait()
                names = first
            else:
                names = second
            return httpx.Response(200, json={"result": [{"path": n} for n in names]})

        def files(response):
            assert response.status_code == 200, response.text
            return {row["remote_filename"]: row["id"] for row in response.json()}

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers=auth_headers,
            ) as client,
        ):
            monkeypatch.setattr(moonraker, "get_http_client", lambda: http)
            async with asyncio.TaskGroup() as group:
                delayed = group.create_task(client.post(f"{path}/sync"))
                try:
                    await asyncio.wait_for(started.wait(), timeout=5)
                    newer = files(await client.post(f"{other_path}/sync"))
                    assert list(newer) == second
                finally:
                    release.set()

            result = files(delayed.result())
            if same_printer:
                assert result == newer
            else:
                assert list(result) == first
            assert files(await client.get(path)) == result
            assert files(await client.get(other_path)) == newer

        with Session(db_session.get_bind()) as reader:
            rows = reader.exec(select(PrinterFile)).all()
            assert {(row.printer_id, row.remote_filename): row.id for row in rows} == {
                **{(printer.id, name): key for name, key in result.items()},
                **{(other.id, name): key for name, key in newer.items()},
            }

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.OCTOPRINT, PrinterProvider.PRUSALINK]
    )
    @pytest.mark.parametrize(
        "damage", ["missing", "partial", "nested", "contradictory"]
    )
    def test_refuses_unconfirmed_provider_inventory(
        self, client, auth_headers, db_session, monkeypatch, provider, damage
    ):
        _, file = self._setup_file(db_session)
        octoprint = provider == PrinterProvider.OCTOPRINT
        key = "files" if octoprint else "children"
        valid = [
            {"name": "bracket.gcode", "size": 100},
            {"name": "external.gcode", "size": 200},
        ]
        broken = {
            "missing": {},
            "partial": {key: [{"name": "next.gcode"}, False]},
            "nested": {
                key: [
                    {
                        "name": "dir",
                        "type": "folder" if octoprint else "FOLDER",
                        "children": {},
                    }
                ]
            },
            "contradictory": {key: [], "error": "private-detail"},
        }
        replies = iter([{key: valid}, broken[damage], {key: []}])

        printer = self._inventory_printer(db_session, monkeypatch, provider, replies)
        self._check_inventory_recovery(client, auth_headers, db_session, printer, file)

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.OCTOPRINT, PrinterProvider.PRUSALINK]
    )
    def test_confirms_folder_contents_before_retiring_nested_files(
        self, client, auth_headers, db_session, monkeypatch, provider
    ):
        octoprint = provider == PrinterProvider.OCTOPRINT
        key = "files" if octoprint else "children"
        folder = {"name": "models", "type": "folder" if octoprint else "FOLDER"}
        part = {"name": "part.gcode", "size": 20}
        populated = {**folder, "children": [part]}
        replies = iter(
            [
                {key: [part, populated]},
                {key: [part, folder]},
                *([] if octoprint else [{"name": "models", "type": "FOLDER"}]),
                {key: [part, {**folder, "children": []}]},
            ]
        )
        printer = self._inventory_printer(db_session, monkeypatch, provider, replies)
        path = f"/api/v1/printers/{printer.id}/files/sync"

        def stored():
            with Session(db_session.get_bind()) as reader:
                return {
                    row.remote_filename: row.id
                    for row in reader.exec(
                        select(PrinterFile).where(PrinterFile.printer_id == printer.id)
                    )
                }

        initial = client.post(path, headers=auth_headers)
        assert initial.status_code == 200
        assert {file["remote_filename"] for file in initial.json()} == {
            "part.gcode",
            "models/part.gcode",
        }
        known = stored()
        prefix = "" if octoprint else "/local/"
        assert set(known) == {prefix + "part.gcode", prefix + "models/part.gcode"}
        assert client.post(path, headers=auth_headers).status_code == 502
        assert stored() == known
        assert client.post(path, headers=auth_headers).status_code == 200
        assert stored() == {prefix + "part.gcode": known[prefix + "part.gcode"]}

    @pytest.mark.parametrize(
        ("status", "body"),
        [
            (200, {"error": "private-detail"}),
            (200, {}),
            (206, {"storage_list": [{"available": True, "path": "/local"}]}),
        ],
    )
    def test_refuses_inventory_from_unconfirmed_storage(
        self, client, auth_headers, db_session, monkeypatch, status, body
    ):
        _, file = self._setup_file(db_session)
        valid = [
            {"name": "bracket.gcode", "size": 100},
            {"name": "external.gcode", "size": 200},
        ]
        storage = iter(
            [
                httpx.Response(404),
                httpx.Response(status, json=body),
                httpx.Response(404),
            ]
        )
        replies = iter([{"children": valid}, {"children": []}])
        printer = self._inventory_printer(
            db_session, monkeypatch, PrinterProvider.PRUSALINK, replies, storage=storage
        )
        self._check_inventory_recovery(client, auth_headers, db_session, printer, file)

    def test_keeps_an_upload_that_prusalink_lists_by_its_short_name(
        self, client, auth_headers, db_session, monkeypatch
    ):
        _, file = self._setup_file(db_session)
        listed = {"name": "BRACKE~1.BGC", "display_name": "bracket__sent.bgcode"}
        printer = self._inventory_printer(
            db_session,
            monkeypatch,
            PrinterProvider.PRUSALINK,
            iter([{"type": "FOLDER", "children": [{**listed, "type": "PRINT_FILE"}]}]),
        )
        sent = upsert_printer_file(
            db_session,
            printer_id=printer.id,
            file_id=file.id,
            remote_filename="bracket__sent.bgcode",
            matched_by="upload_history",
            storage_root="local",
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/files/sync", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        [row] = response.json()
        assert (row["id"], row["remote_filename"]) == (sent.id, "bracket__sent.bgcode")
        assert row["missing_since"] is None

    def test_accepts_short_names_without_display_labels(
        self, client, auth_headers, db_session, monkeypatch
    ):
        replies = iter(
            [
                {
                    "files": [
                        {"name": "CUBE~1.GCO", "display_name": None},
                        {"name": "CUBE~2.GCO", "display_name": ""},
                        {"name": "CUBE~3.GCO", "display_name": "cube.gcode"},
                    ]
                }
            ]
        )
        printer = self._inventory_printer(
            db_session, monkeypatch, PrinterProvider.PRUSALINK, replies
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/files/sync", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert {file["remote_filename"] for file in response.json()} == {
            "CUBE~1.GCO",
            "CUBE~2.GCO",
            "cube.gcode",
        }

    @staticmethod
    def _inventory_printer(db_session, monkeypatch, provider, replies, *, storage=None):
        octoprint = provider == PrinterProvider.OCTOPRINT
        url = "http://10.0.0.1"
        if octoprint:
            credentials = {"octoprint_url": url, "octoprint_api_key": "test-key"}
            adapter = "OctoPrintClient"
            endpoint = "/api/files"
        else:
            credentials = {
                "prusalink_url": url,
                "prusalink_auth_mode": "api_key",
                "prusalink_api_key": "test-key",
            }
            adapter = "PrusaLinkClient"
            endpoint = "/api/v1/files/local/"
        printer = build_printer(db_session, provider=provider, **credentials)

        def respond(request):
            if not octoprint and request.url.path == "/api/v1/storage":
                return next(storage) if storage is not None else httpx.Response(404)
            assert request.url.path.startswith(endpoint)
            return httpx.Response(200, json=next(replies))

        monkeypatch.setattr(
            printer_provider,
            adapter,
            partial(
                getattr(printer_provider, adapter),
                transport=httpx.MockTransport(respond),
            ),
        )
        return printer

    @pytest.mark.parametrize(
        "invalid",
        [
            *(
                pytest.param(
                    {
                        "result": [
                            {"path": "part.gcode", **left},
                            {"path": "/part.gcode", **right},
                        ][::step]
                    },
                    id=f"conflict-{field}-{order}",
                )
                for field, left, right in [
                    ("size", {"size": 10}, {"size": 20}),
                    ("digest", {"sha256": "a" * 64}, {"hash": "b" * 64}),
                    ("modified", {"modified": 100}, {"modified": 101}),
                    ("omitted", {}, {"size": 0}),
                ]
                for order, step in [("forward", 1), ("reverse", -1)]
            ),
            pytest.param({}, id="missing"),
            pytest.param({"result": None}, id="null"),
            pytest.param({"result": ["bracket.gcode"]}, id="string"),
            pytest.param({"result": [{"path": "new.gcode"}, {}]}, id="partial"),
            pytest.param({"result": [], "error": {"code": 1}}, id="error"),
            pytest.param({"result": [{"path": "bad\0name.gcode"}]}, id="null-byte"),
            pytest.param({"result": [{"path": "a", "sha256": ["bad"]}]}, id="digest"),
            pytest.param({"result": [{"path": "a", "size": 2**64}]}, id="size"),
            pytest.param({"result": [{"path": "a", "modified": 1e100}]}, id="time"),
            *(
                pytest.param(
                    {"result": [{"path": "a", "sha256": value}]}, id=f"digest-{kind}"
                )
                for kind, value in [
                    ("list", []),
                    ("dict", {}),
                    ("false", False),
                    ("zero", 0),
                ]
            ),
            pytest.param(
                {"result": [{"path": "a", "modified": "bad"}]}, id="date-text"
            ),
            pytest.param({"result": [{"path": "a", "modified": {}}]}, id="date-object"),
        ],
    )
    def test_incomplete_inventory_preserves_known_files(
        self, client, auth_headers, db_session, monkeypatch, invalid
    ):
        _, file = self._setup_file(db_session)
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        listing = [
            {"path": "bracket.gcode", "size": 100},
            {"path": "external.gcode", "size": 200},
        ]
        replies = iter([{"result": listing}, invalid, {"result": []}])

        def respond(request):
            assert request.url.path == "/server/files/list"
            assert request.url.params["root"] == "gcodes"
            return httpx.Response(200, json=next(replies))

        http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        monkeypatch.setattr(moonraker, "get_http_client", lambda: http)

        self._check_inventory_recovery(client, auth_headers, db_session, printer, file)

    @staticmethod
    def _check_inventory_recovery(client, auth_headers, db_session, printer, file):
        path = f"/api/v1/printers/{printer.id}/files"

        def sync():
            return client.post(f"{path}/sync", headers=auth_headers)

        def stored():
            with Session(db_session.get_bind()) as reader:
                return {
                    row.remote_filename: (row.id, row.file_id, row.missing_since)
                    for row in reader.exec(
                        select(PrinterFile).where(PrinterFile.printer_id == printer.id)
                    )
                }

        assert sync().status_code == 200
        before = stored()
        prefix = "/local/" if printer.provider == PrinterProvider.PRUSALINK else ""
        bracket = prefix + "bracket.gcode"
        assert set(before) == {bracket, prefix + "external.gcode"}
        linked, external = before[bracket], before[prefix + "external.gcode"]
        assert linked[1:] == (file.id, None)
        assert external[1:] == (None, None)

        failure = sync()
        assert failure.status_code == 502
        assert failure.json()["detail"] == "provider_invalid_response"
        assert stored() == before
        visible = client.get(path, headers=auth_headers)
        assert visible.status_code == 200
        assert {row["id"] for row in visible.json()} == {linked[0], external[0]}
        assert {row["remote_filename"] for row in visible.json()} == {
            "bracket.gcode",
            "external.gcode",
        }

        assert sync().status_code == 200
        remaining = stored()
        assert set(remaining) == {bracket}
        assert remaining[bracket][:2] == linked[:2]
        assert remaining[bracket][2] is not None

    def test_inventory_resolves_library_visibility_once(
        self, client, db_session, make_model, make_file, make_collection, sql_statements
    ):
        headers = user_headers(db_session, "inventory-reader")
        viewer = db_session.exec(
            select(User).where(User.username == "inventory-reader")
        ).one()
        printer = build_printer(db_session)
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)
        shared = make_collection("Shared")
        hidden = make_collection("Hidden")
        grant_collection_role(db_session, viewer, shared)
        path = f"/api/v1/printers/{printer.id}/files"
        expected = {}
        counts = []
        for i in range(32):
            folder = make_collection(
                f"Folder {i}", parent=shared if i % 2 == 0 else hidden
            )
            model = make_model(f"Model {i}", collection=folder, trashed=i % 5 == 4)
            file = make_file(model)
            row = build_printer_file(
                db_session, printer, file=file if i % 7 != 6 else None
            )
            expected[row.remote_filename] = (
                model.id if i % 2 == 0 and i % 5 != 4 and i % 7 != 6 else None
            )
            if i in (3, 31):
                with sql_statements.recording():
                    response = client.get(path, headers=headers)
                assert response.status_code == 200
                assert [
                    (r["remote_filename"], r["model_id"]) for r in response.json()
                ] == sorted(expected.items())
                counts.append(sql_statements.count)
        assert counts[0] == counts[1], counts

    def _setup_file(self, db_session: Session):

        m = build_model(db_session, name="Bracket", slug="bracket", hash="b" * 64)
        f = build_file(
            db_session,
            m,
            path="/data/bracket.gcode",
            filename="bracket.gcode",
            file_type="gcode",
            version=1,
            size_bytes=100,
            sha256="c" * 64,
        )
        return m, f

    def test_list_printer_files_reports_files_we_do_not_own(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from app.db.models import PrinterFile

        m, f = self._setup_file(db_session)
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                file_id=f.id,
                remote_filename="bracket.gcode",
                size_bytes=100,
                matched_by="filename",
            )
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                remote_filename="external.gcode",
                size_bytes=200,
                matched_by="external",
            )
        )
        db_session.commit()

        resp = client.get(f"/api/v1/printers/{p.id}/files", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2
        matched = next(row for row in data if row["remote_filename"] == "bracket.gcode")
        assert matched["file_id"] == f.id
        assert matched["model_id"] == m.id
        assert matched["model_name"] == "Bracket"
        external = next(
            row for row in data if row["remote_filename"] == "external.gcode"
        )
        assert external["file_id"] is None

    def test_sync_printer_files_requires_auth(
        self, client: TestClient, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(f"/api/v1/printers/{p.id}/files/sync")
        assert resp.status_code == 401

    def test_sync_printer_files_uses_provider(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        _, f = self._setup_file(db_session)
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.list_files",
            new_callable=AsyncMock,
        ) as mock_list:
            mock_list.return_value = [{"path": "bracket.gcode", "size": 100}]
            resp = client.post(
                f"/api/v1/printers/{p.id}/files/sync",
                headers=auth_headers,
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data[0]["file_id"] == f.id
        assert data[0]["matched_by"] == "filename"

    def test_sync_printer_files_deletes_remote_files_missing_from_provider(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                remote_filename="deleted-in-mainsail.gcode",
                matched_by="external",
            )
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                remote_filename="still-there.gcode",
                matched_by="external",
            )
        )
        db_session.commit()

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.list_files",
            new_callable=AsyncMock,
        ) as mock_list:
            mock_list.return_value = [{"path": "still-there.gcode", "size": 123}]
            resp = client.post(
                f"/api/v1/printers/{p.id}/files/sync",
                headers=auth_headers,
            )

        assert resp.status_code == 200
        assert [row["remote_filename"] for row in resp.json()] == ["still-there.gcode"]
        remaining = db_session.exec(
            select(PrinterFile).where(PrinterFile.printer_id == p.id)
        ).all()
        assert [row.remote_filename for row in remaining] == ["still-there.gcode"]

    def test_deleting_a_printer_file_resyncs_the_inventory(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        deleted = PrinterFile(
            printer_id=p.id,
            remote_filename="deleted.gcode",
            matched_by="external",
        )
        kept = PrinterFile(
            printer_id=p.id,
            remote_filename="kept.gcode",
            matched_by="external",
        )
        db_session.add_all([deleted, kept])
        db_session.commit()
        db_session.refresh(deleted)

        with (
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.delete_file",
                new_callable=AsyncMock,
            ) as mock_delete,
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.list_files",
                new_callable=AsyncMock,
            ) as mock_list,
        ):
            mock_delete.return_value = {"result": "ok"}
            mock_list.return_value = [{"path": "kept.gcode", "size": 123}]
            resp = client.delete(
                f"/api/v1/printers/{p.id}/files/{deleted.id}",
                headers={
                    **auth_headers,
                    "If-Match": printer_files.deletion_etag(deleted, p),
                },
            )

        assert resp.status_code == 200
        assert [row["remote_filename"] for row in resp.json()] == ["kept.gcode"]
        mock_delete.assert_awaited_once_with("deleted.gcode")
        remaining = db_session.exec(
            select(PrinterFile).where(PrinterFile.printer_id == p.id)
        ).all()
        assert [row.remote_filename for row in remaining] == ["kept.gcode"]

    def test_sync_unsupported_provider(
        self, client: TestClient, db_session: Session, auth_headers
    ):
        p = build_printer(
            db_session,
            name="Centauri",
            provider="elegoo_centauri",
            moonraker_url="",
            elegoo_centauri_host="192.0.2.5",
            elegoo_centauri_mainboard_id="board",
        )
        resp = client.post(f"/api/v1/printers/{p.id}/files/sync", headers=auth_headers)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "operation_not_supported_for_provider"

    def test_non_superuser_cannot_list_printer_files(
        self, client: TestClient, db_session: Session
    ):
        headers = user_headers(db_session, "viewer")
        viewer = db_session.exec(select(User).where(User.username == "viewer")).one()
        allowed = build_collection(
            db_session, name="Allowed", slug="allowed", path="allowed"
        )
        denied = build_collection(
            db_session, name="Denied", slug="denied", path="denied"
        )
        db_session.add_all([allowed, denied])
        db_session.commit()
        db_session.refresh(allowed)
        db_session.refresh(denied)
        grant_collection_role(db_session, viewer, allowed, CollectionRole.VIEW)
        allowed_model = build_model(
            db_session,
            name="Allowed model",
            slug="allowed-model",
            hash="1" * 64,
            collection_id=allowed.id,
        )
        denied_model = build_model(
            db_session,
            name="Denied model",
            slug="denied-model",
            hash="2" * 64,
            collection_id=denied.id,
        )
        db_session.add_all([allowed_model, denied_model])
        db_session.commit()
        db_session.refresh(allowed_model)
        db_session.refresh(denied_model)
        allowed_file = build_file(
            db_session,
            allowed_model,
            path="/data/allowed.gcode",
            filename="allowed.gcode",
            file_type=FileType.GCODE,
            size_bytes=100,
            sha256="3" * 64,
        )
        denied_file = build_file(
            db_session,
            denied_model,
            path="/data/denied.gcode",
            filename="denied.gcode",
            file_type=FileType.GCODE,
            size_bytes=100,
            sha256="4" * 64,
        )
        printer = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add_all([allowed_file, denied_file, printer])
        db_session.commit()
        db_session.refresh(allowed_file)
        db_session.refresh(denied_file)
        db_session.refresh(printer)
        db_session.add_all(
            [
                PrinterFile(
                    printer_id=printer.id,
                    file_id=allowed_file.id,
                    remote_filename="allowed.gcode",
                    matched_by="filename",
                ),
                PrinterFile(
                    printer_id=printer.id,
                    file_id=denied_file.id,
                    remote_filename="denied.gcode",
                    matched_by="filename",
                ),
                PrinterFile(
                    printer_id=printer.id,
                    remote_filename="external.gcode",
                    matched_by="external",
                ),
            ]
        )
        db_session.commit()

        resp = client.get(f"/api/v1/printers/{printer.id}/files", headers=headers)

        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"

    def test_non_superuser_cannot_send_to_printer(
        self, client: TestClient, db_session: Session
    ):
        headers = user_headers(db_session, "editor")
        collection = build_collection(
            db_session, name="Private", slug="private", path="private"
        )
        model = build_model(
            db_session,
            name="Private model",
            slug="private-model",
            hash="5" * 64,
            collection_id=collection.id,
        )
        file_row = build_file(
            db_session,
            model,
            path="/data/private.gcode",
            filename="private.gcode",
            file_type=FileType.GCODE,
            size_bytes=100,
            sha256="6" * 64,
        )
        printer = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add_all([file_row, printer])
        db_session.commit()
        db_session.refresh(file_row)
        db_session.refresh(printer)

        resp = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": file_row.id, "start_print": False},
            headers=headers,
        )

        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"

    def test_refuses_a_conflicting_remote_revision(
        self, client, auth_headers, db_session, monkeypatch
    ):
        model, file = self._setup_file(db_session)
        other = build_file(
            db_session, model, filename="second.gcode", file_type="gcode", version=2
        )
        printer = build_printer(db_session)
        remote = build_printer_file(
            db_session, printer, file=file, matched_by="upload_history"
        )
        status = AsyncMock()
        start = AsyncMock()
        monkeypatch.setattr(MoonrakerProvider, "query_status", status)
        monkeypatch.setattr(MoonrakerProvider, "start", start)
        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            json={"remote_filename": remote.remote_filename, "file_id": other.id},
            headers=auth_headers,
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "file_not_found"
        status.assert_not_awaited()
        start.assert_not_awaited()
        with Session(db_session.get_bind()) as reader:
            assert reader.exec(select(PrintJob)).all() == []
            assert reader.get(PrinterDispatchLease, printer.id) is None

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_records_the_remote_start_before_contacting_the_provider(
        self, client, auth_headers, db_session, monkeypatch
    ):
        _, file = self._setup_file(db_session)
        printer = build_printer(db_session)
        remote = build_printer_file(
            db_session, printer, file=file, matched_by="upload_history"
        )
        pid = printer.id
        starts = []

        async def send(_provider, filename):
            with Session(db_session.get_bind()) as reader:
                lease = reader.get_one(PrinterDispatchLease, pid)
                job = reader.get_one(PrintJob, lease.job_id)
                starts.append(
                    (
                        job.id,
                        filename,
                        job.file_id,
                        job.start_requested_at,
                        job.start_confirmed_at,
                    )
                )
            return {"result": "ok"}

        monkeypatch.setattr(MoonrakerProvider, "start", send)
        response = client.post(
            f"/api/v1/printers/{pid}/start",
            json={"remote_filename": remote.remote_filename},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        with Session(db_session.get_bind()) as reader:
            job = reader.exec(select(PrintJob)).one()
            assert job.start_requested_at is not None
            assert job.start_confirmed_at is not None
            assert job.state == PrintJobState.STARTED
            assert starts == [
                (
                    response.json()["id"],
                    remote.remote_filename,
                    file.id,
                    job.start_requested_at,
                    None,
                )
            ]

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_start_matched_printer_file_creates_vault_job(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from app.db.models import PrinterFile

        m, f = self._setup_file(db_session)
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                file_id=f.id,
                remote_filename="folder/bracket.gcode",
                matched_by="upload_history",
            )
        )
        db_session.commit()

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
        ) as mock_start:
            mock_start.return_value = {"result": "ok"}
            resp = client.post(
                f"/api/v1/printers/{p.id}/start",
                json={"remote_filename": "folder/bracket.gcode"},
                headers=auth_headers,
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["file_id"] == f.id
        assert data["model_id"] == m.id
        assert data["source"] == "vault"
        assert data["state"] == "started"
        mock_start.assert_awaited_once_with("folder/bracket.gcode")

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    @pytest.mark.parametrize("name", ["external.gcode", " external.gcode"])
    def test_start_external_printer_file_creates_external_job(
        self, client: TestClient, auth_headers, db_session: Session, name
    ):
        from app.db.models import SENTINEL_FILE_HASH, PrinterFile

        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=p.id,
                remote_filename=name,
                matched_by="external",
            )
        )
        db_session.commit()

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
        ) as mock_start:
            mock_start.return_value = {"result": "ok"}
            resp = client.post(
                f"/api/v1/printers/{p.id}/start",
                json={"remote_filename": name},
                headers=auth_headers,
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["source"] == "external"
        sentinel_file = db_session.get(File, data["file_id"])
        assert sentinel_file is not None
        assert sentinel_file.sha256 == SENTINEL_FILE_HASH
        mock_start.assert_awaited_once_with(name)

    def test_a_refused_external_start_leaves_no_placeholder(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        for placeholder in (
            select(File).where(File.sha256 == SENTINEL_FILE_HASH),
            select(Model).where(Model.hash == SENTINEL_MODEL_HASH),
        ):
            db_session.delete(db_session.exec(placeholder).one())
            db_session.commit()

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            json={
                "remote_filename": "external.gcode",
                "feed_assignment": [
                    {
                        "filament_index": 0,
                        "slot_key": "ams:0:0",
                        "expected_material": "PLA",
                        "expected_color": "#938245",
                    }
                ],
            },
            headers=auth_headers,
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "feed_mapping_unsupported"
        assert db_session.exec(select(Model)).all() == []
        assert db_session.exec(select(File)).all() == []

    def test_a_file_of_unknown_filaments_does_not_start_on_a_cfs(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        build_material_slot(
            db_session,
            printer,
            slot_key="creality_cfs:1:A",
            source=MaterialSource.CREALITY_CFS,
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
        ) as start:
            response = client.post(
                f"/api/v1/printers/{printer.id}/start",
                json={"remote_filename": "external.gcode"},
                headers=auth_headers,
            )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "feed_state_unknown"
        start.assert_not_awaited()

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_a_first_external_start_keeps_its_record(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        for placeholder in (
            select(File).where(File.sha256 == SENTINEL_FILE_HASH),
            select(Model).where(Model.hash == SENTINEL_MODEL_HASH),
        ):
            db_session.delete(db_session.exec(placeholder).one())
            db_session.commit()

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ):
            response = client.post(
                f"/api/v1/printers/{printer.id}/start",
                json={"remote_filename": "external.gcode"},
                headers=auth_headers,
            )

        assert response.status_code == 200, response.text
        db_session.expire_all()
        job = db_session.exec(select(PrintJob)).one()
        assert (job.source, job.state) == ("external", PrintJobState.STARTED)
        assert db_session.get_one(File, job.file_id).sha256 == SENTINEL_FILE_HASH

    def test_start_bambu_provider(
        self, client: TestClient, db_session: Session, auth_headers
    ):
        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )

        with (
            patch(
                "app.modules.printing.bambu_adapter.BambuLanProvider.query_status",
                new_callable=AsyncMock,
            ) as status,
            patch(
                "app.modules.printing.bambu_adapter.BambuLanProvider.start",
                new_callable=AsyncMock,
            ) as start,
        ):
            path = f"/api/v1/printers/{p.id}/start"
            archive = client.post(
                path, json={"remote_filename": "project.3mf"}, headers=auth_headers
            )
            assert archive.status_code == 409
            status.assert_not_awaited()
            status.return_value = {
                "result": {"status": {"print_stats": {"state": "printing"}}}
            }
            busy = client.post(
                path, json={"remote_filename": "part.gcode"}, headers=auth_headers
            )
            assert busy.status_code == 409
            start.assert_not_awaited()
            status.return_value = {
                "result": {"status": {"print_stats": {"state": "standby"}}}
            }
            resp = client.post(
                path, json={"remote_filename": "part.gcode"}, headers=auth_headers
            )
            start.assert_awaited_once_with("part.gcode")

        assert resp.status_code == 200

    def test_sync_provider_error_sets_last_error(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.list_files",
            new_callable=AsyncMock,
            side_effect=ProviderError("boom", code="printer_offline"),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/files/sync", headers=auth_headers
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"
        db_session.refresh(p)
        assert p.last_error == "boom"

    def test_delete_file_unsupported_provider_409(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session,
            name="Centauri",
            provider="elegoo_centauri",
            elegoo_url="http://10.0.0.1:3030",
        )

        resp = client.delete(f"/api/v1/printers/{p.id}/files/1", headers=auth_headers)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "operation_not_supported_for_provider"

    def test_delete_file_404_unknown_printer_file(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.delete(
            f"/api/v1/printers/{p.id}/files/99999", headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_file_not_found"

    def test_delete_file_provider_error_sets_last_error(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        row = PrinterFile(
            printer_id=p.id, remote_filename="stuck.gcode", matched_by="external"
        )
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.delete_file",
            new_callable=AsyncMock,
            side_effect=ProviderError("boom", code="printer_offline"),
        ):
            resp = client.delete(
                f"/api/v1/printers/{p.id}/files/{row.id}",
                headers={
                    **auth_headers,
                    "If-Match": printer_files.deletion_etag(row, p),
                },
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"
        db_session.refresh(p)
        assert p.last_error == "boom"

    def test_delete_file_falls_back_to_cached_list_when_resync_fails(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        deleted = PrinterFile(
            printer_id=p.id, remote_filename="deleted.gcode", matched_by="external"
        )
        kept = PrinterFile(
            printer_id=p.id, remote_filename="kept.gcode", matched_by="external"
        )
        db_session.add_all([deleted, kept])
        db_session.commit()
        db_session.refresh(deleted)

        with (
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.delete_file",
                new_callable=AsyncMock,
                return_value={"result": "ok"},
            ),
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.list_files",
                new_callable=AsyncMock,
                side_effect=ProviderError("boom", code="printer_offline"),
            ),
        ):
            resp = client.delete(
                f"/api/v1/printers/{p.id}/files/{deleted.id}",
                headers={
                    **auth_headers,
                    "If-Match": printer_files.deletion_etag(deleted, p),
                },
            )
        assert resp.status_code == 200
        assert [row["remote_filename"] for row in resp.json()] == ["kept.gcode"]

    def test_hides_a_library_file_the_caller_may_not_see(
        self, client: TestClient, db_session: Session
    ) -> None:
        """A printer's file list may name a revision from a private collection.

        The remote filename is the printer's own and is always shown; what must not
        leak is the *library* row it matched to — the model's name and the original
        filename it was uploaded under both name something in a collection the caller
        has no access to.
        """
        from app.db.models import (
            FileType,
            PrinterFile,
            PrinterRole,
        )

        private = build_collection(
            db_session, name="Private", slug="private-files", path="private-files"
        )
        model = build_model(
            db_session,
            name="Secret",
            slug="secret-model",
            hash="7" * 64,
            collection_id=private.id,
        )
        artifact = build_file(
            db_session,
            model,
            path="secret.gcode",
            filename="secret.gcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=10,
            sha256="8" * 64,
        )
        printer = build_printer(
            db_session, name="Shared fleet", moonraker_url="http://fleet.local:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=printer.id,
                file_id=artifact.id,
                remote_filename="secret.gcode",
                matched_by="upload_history",
            )
        )
        db_session.commit()
        headers = user_headers(db_session, "fleet-operator")
        grant_printer(db_session, "fleet-operator", printer, PrinterRole.VIEW)

        response = client.get(f"/api/v1/printers/{printer.id}/files", headers=headers)

        assert response.status_code == 200, response.text
        listed = next(
            row for row in response.json() if row["remote_filename"] == "secret.gcode"
        )
        assert listed["model_id"] is None
        assert listed["model_name"] is None
        assert listed["original_filename"] is None

    def test_hides_a_library_file_whose_model_was_trashed(
        self, client: TestClient, db_session: Session
    ) -> None:
        from app.core.time import utcnow
        from app.db.models import (
            FileType,
            PrinterFile,
            PrinterRole,
        )

        model = build_model(
            db_session, name="Trashed host", slug="trashed-host", hash="6" * 64
        )
        artifact = build_file(
            db_session,
            model,
            path="trashed.gcode",
            filename="trashed.gcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=10,
            sha256="5" * 64,
        )
        printer = build_printer(
            db_session, name="Fleet", moonraker_url="http://fleet2.local:7125"
        )
        db_session.add(
            PrinterFile(
                printer_id=printer.id,
                file_id=artifact.id,
                remote_filename="trashed.gcode",
                matched_by="upload_history",
            )
        )
        model.deleted_at = utcnow()
        db_session.add(model)
        db_session.commit()
        headers = user_headers(db_session, "trashed-fleet-operator")
        grant_printer(db_session, "trashed-fleet-operator", printer, PrinterRole.VIEW)

        response = client.get(f"/api/v1/printers/{printer.id}/files", headers=headers)

        # The bytes are still on the machine, but the library row is in the trash
        # and must not be surfaced through a side door.
        listed = next(
            row for row in response.json() if row["remote_filename"] == "trashed.gcode"
        )
        assert listed["model_name"] is None


class TestStartPrinterFile:
    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_start_with_explicit_file_id_creates_vault_job(
        self, client: TestClient, auth_headers, db_session: Session
    ):

        m = build_model(
            db_session, name="Explicit", slug="explicit-file", hash="e" * 64
        )
        f = build_file(
            db_session,
            m,
            path="/data/explicit.gcode",
            filename="explicit.gcode",
            file_type="gcode",
            version=1,
            size_bytes=10,
            sha256="f" * 64,
        )
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.refresh(f)
        db_session.refresh(p)

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/start",
                json={"remote_filename": "explicit.gcode", "file_id": f.id},
                headers=auth_headers,
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["source"] == "vault"
        assert data["file_id"] == f.id

    def test_start_with_explicit_file_id_rejects_non_gcode(
        self, client: TestClient, auth_headers, db_session: Session
    ):

        m = build_model(
            db_session, name="NonGcode", slug="non-gcode-start", hash="g" * 64
        )
        f = build_file(
            db_session,
            m,
            path="/data/model.stl",
            filename="model.stl",
            file_type="stl",
            version=1,
            size_bytes=10,
            sha256="h" * 64,
        )
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.refresh(f)
        db_session.refresh(p)

        resp = client.post(
            f"/api/v1/printers/{p.id}/start",
            json={"remote_filename": "model.stl", "file_id": f.id},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "file_not_gcode"

    def test_start_non_superuser_sentinel_403(
        self, client: TestClient, db_session: Session
    ):
        headers = user_headers(db_session, "start-editor")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/start",
            json={"remote_filename": "unmatched.gcode"},
            headers=headers,
        )
        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_start_provider_error_marks_job_failed(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
            side_effect=ProviderError("boom", code="printer_offline"),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/start",
                json={"remote_filename": "unmatched.gcode"},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"
        job = db_session.exec(select(PrintJob).where(PrintJob.printer_id == p.id)).one()
        assert job.state == PrintJobState.FAILED

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_start_generic_exception_marks_job_failed(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
            side_effect=RuntimeError("secret stack"),
        ) as start:
            resp = client.post(
                f"/api/v1/printers/{p.id}/start",
                json={"remote_filename": "unmatched.gcode"},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "provider_error"
        assert "secret stack" not in resp.text
        start.assert_awaited_once()
        job = db_session.exec(select(PrintJob).where(PrintJob.printer_id == p.id)).one()
        assert job.state == PrintJobState.FAILED

    def test_refuses_to_start_when_the_provider_cannot_start_a_print(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        from dataclasses import replace

        from app.modules.printing.printer_provider import MoonrakerProvider

        printer = build_printer(
            db_session, name="No start", moonraker_url="http://nostart.local:7125"
        )
        no_start = replace(MoonrakerProvider.capabilities, supported=frozenset())

        with patch.object(MoonrakerProvider, "capabilities", no_start):
            response = client.post(
                f"/api/v1/printers/{printer.id}/start",
                headers=auth_headers,
                json={"remote_filename": "part.gcode"},
            )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "operation_not_supported_for_provider"


@pytest.mark.usefixtures("moonraker_that_has_not_printed")
class TestStartOnAnUnreleasedBed:
    """A part on the bed stops every start, not only the queue's."""

    @pytest.fixture
    def printer(self, db_session: Session) -> Printer:
        return build_printer(db_session, operator_release_required=True)

    @pytest.fixture
    def sent(self, monkeypatch) -> AsyncMock:
        start = AsyncMock(return_value={"result": "ok"})
        monkeypatch.setattr(MoonrakerProvider, "start", start)
        return start

    @pytest.fixture
    def finished(self, db_session: Session):
        """A finished print, and what was said about the bed after it."""

        def _finished(printer: Printer, gate: OperatorGateState, **overrides):
            model = build_model(db_session)
            artifact = build_file(db_session, model, file_type=FileType.GCODE)
            return build_print_job(
                db_session,
                artifact,
                printer=printer,
                state=PrintJobState.COMPLETED,
                source="vault",
                started_at=utcnow() - timedelta(hours=2),
                finished_at=utcnow() - timedelta(hours=1),
                operator_gate_state=gate,
                **overrides,
            )

        return _finished

    @staticmethod
    def _start(client, headers, printer):
        return client.post(
            f"/api/v1/printers/{printer.id}/start",
            json={"remote_filename": "next.gcode"},
            headers=headers,
        )

    def test_refuses_until_the_bed_is_released(
        self, client, auth_headers, db_session, printer, finished, sent
    ):
        job = finished(printer, OperatorGateState.PENDING)

        refused = self._start(client, auth_headers, printer)

        assert (refused.status_code, refused.json()) == (
            409,
            {"detail": "bed_release_required"},
        )
        sent.assert_not_awaited()
        assert db_session.exec(select(PrintJob.id)).all() == [job.id]
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

        released = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            json={"action": "release"},
            headers=auth_headers,
        )
        assert released.status_code == 200, released.text
        started = self._start(client, auth_headers, printer)

        assert started.status_code == 200, started.text
        sent.assert_awaited_once()

    @pytest.mark.parametrize(
        ("gate", "overrides"),
        [
            pytest.param(OperatorGateState.NOT_REQUIRED, {}, id="never-asked"),
            pytest.param(OperatorGateState.RELEASED, {}, id="released"),
            pytest.param(OperatorGateState.HELD, {}, id="held"),
            pytest.param(
                OperatorGateState.PENDING, {"deleted_at": utcnow()}, id="trashed"
            ),
        ],
    )
    def test_starts_when_no_release_is_awaited(
        self,
        client,
        auth_headers,
        db_session,
        printer,
        finished,
        sent,
        gate,
        overrides,
    ):
        job = finished(printer, gate, **overrides)

        started = self._start(client, auth_headers, printer)

        assert started.status_code == 200, started.text
        sent.assert_awaited_once()
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job.id).operator_gate_state is gate

    def test_starts_while_another_printer_waits(
        self, client, auth_headers, db_session, printer, finished, sent
    ):
        finished(build_printer(db_session), OperatorGateState.PENDING)

        started = self._start(client, auth_headers, printer)

        assert started.status_code == 200, started.text
        sent.assert_awaited_once()

    def test_refuses_a_bed_filled_while_the_printer_was_asked(
        self, client, auth_headers, db_session, printer, finished, sent, monkeypatch
    ):
        """Another print can end between the first check and the command."""
        ask = MoonrakerProvider.last_run
        printer_id = printer.id

        async def last_run(provider):
            finished(db_session.get_one(Printer, printer_id), OperatorGateState.PENDING)
            return await ask(provider)

        monkeypatch.setattr(MoonrakerProvider, "last_run", last_run)

        refused = self._start(client, auth_headers, printer)

        assert (refused.status_code, refused.json()) == (
            409,
            {"detail": "bed_release_required"},
        )
        sent.assert_not_awaited()
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
        attempt = db_session.exec(
            select(PrintJob).where(PrintJob.source == "external")
        ).one()
        assert (attempt.state, attempt.error, attempt.started_at) == (
            PrintJobState.FAILED,
            "bed_release_required",
            None,
        )
