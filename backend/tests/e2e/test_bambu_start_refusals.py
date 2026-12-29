"""A Bambu printer that cannot print says so and costs the queue one job at most.

Without Developer Mode a printer acknowledges a start and does nothing. Several
nozzles need a start PrintStash does not have. Neither may upload file after
file, hide a print that is running, or leave a person guessing.
"""

import pytest

from app.api.v1 import printers
from app.db.models import PrinterProvider, PrinterStatus
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import BambuLanProvider
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_bambu import FakeFtpTls, FakePanel, make_mqtt_factory
from tests.fakes.print_sim import PrintSim

QUEUE = "/api/v1/fleet/queue"
SIGNED_COMMANDS_ONLY = "20000000"


def _bambu(db, serial):
    return build_printer(
        db,
        provider=PrinterProvider.BAMBU_LAN,
        status=PrinterStatus.READY,
        bambu_host="127.0.0.1",
        bambu_serial=serial,
        bambu_access_code="12345678",
    )


def _connected(printer, monkeypatch, **behaviour):
    factory, wires = make_mqtt_factory(
        PrintSim(total_mm=1000, total_seconds=10, print_seconds=1), **behaviour
    )
    provider = BambuLanProvider(
        "127.0.0.1", printer.bambu_serial, "12345678", mqtt_client_factory=factory
    )
    provider.answer_timeout = 0.02
    files = FakeFtpTls()
    monkeypatch.setattr(provider, "_ftps_client", lambda: files)
    monkeypatch.setattr(printers, "_provider_client", lambda *_: provider)
    return provider, wires, files


def _sliced_project(db, name="Refused start demo"):
    artifact = a_gcode_artifact(db, name)
    get_backend().write_bytes(b"G28\n", artifact.path)
    return artifact


class TestQueue:
    @pytest.mark.asyncio
    async def test_a_printer_that_refuses_commands_stops_taking_queued_jobs(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "01P00A000000001")
        artifact = _sliced_project(e2e_db)
        refusing, wires, files = _connected(printer, monkeypatch, acknowledge_only=True)
        body = {"file_id": artifact.id, "printer_id": printer.id}
        first = await api.post(QUEUE, json=body, headers=superuser_headers)
        second = await api.post(QUEUE, json=body, headers=superuser_headers)

        assert await dispatch_next(lambda _: refusing) == first.json()["id"]
        assert await dispatch_next(lambda _: refusing) is None

        queue = await api.get(QUEUE, headers=superuser_headers)
        jobs = {row["id"]: row for row in queue.json()}
        history = await api.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=superuser_headers
        )
        refused = next(row for row in history.json() if row["id"] == first.json()["id"])
        assert (refused["state"], refused["error"], refused["retryable"]) == (
            "failed",
            "bambu_command_not_accepted",
            True,
        )
        waiting = jobs[second.json()["id"]]
        assert (waiting["state"], waiting["blocked_reason"]) == (
            "queued",
            "bambu_command_not_accepted",
        )
        shown = await api.get(
            f"/api/v1/printers/{printer.id}", headers=superuser_headers
        )
        assert (shown.json()["drain_mode"], shown.json()["drain_reason"]) == (
            True,
            "bambu_command_not_accepted",
        )
        assert len(files.files) == 1

        accepting, _, _ = _connected(printer, monkeypatch)
        resumed = await api.patch(
            f"/api/v1/fleet/printers/{printer.id}/routing",
            json={"drain_mode": False},
            headers=superuser_headers,
        )
        assert resumed.status_code == 200, resumed.text
        assert await dispatch_next(lambda _: accepting) == second.json()["id"]

    @pytest.mark.asyncio
    async def test_a_print_that_starts_after_the_refusal_is_still_recorded(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "01P00A000000001")
        artifact = _sliced_project(e2e_db)
        refusing, _, _ = _connected(printer, monkeypatch, acknowledge_only=True)
        body = {"file_id": artifact.id, "printer_id": printer.id}
        await api.post(QUEUE, json=body, headers=superuser_headers)
        await dispatch_next(lambda _: refusing)

        await PrinterHub()._handle_status(
            printer.id,
            refusing._normalize_status(
                {
                    "print": {
                        "gcode_state": "RUNNING",
                        "gcode_file": "/cache/late.gcode",
                        "subtask_id": "1742",
                    }
                }
            ),
            provider=PrinterProvider.BAMBU_LAN,
        )

        history = await api.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=superuser_headers
        )
        assert sorted(row["state"] for row in history.json()) == ["failed", "printing"]

    @pytest.mark.asyncio
    async def test_a_printer_without_developer_mode_costs_no_upload(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "01P00A000000001")
        artifact = _sliced_project(e2e_db)
        locked, _, files = _connected(
            printer, monkeypatch, panel=FakePanel(functions=SIGNED_COMMANDS_ONLY)
        )
        body = {"file_id": artifact.id, "printer_id": printer.id}
        await api.post(QUEUE, json=body, headers=superuser_headers)

        await dispatch_next(lambda _: locked)

        shown = await api.get(
            f"/api/v1/printers/{printer.id}", headers=superuser_headers
        )
        assert shown.json()["drain_reason"] == "bambu_commands_unauthorized"
        assert files.files == {}

    @pytest.mark.asyncio
    async def test_a_job_for_several_nozzles_waits_with_the_reason(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "09400A000000001")
        artifact = _sliced_project(e2e_db)
        provider, wires, files = _connected(printer, monkeypatch)
        queued = await api.post(
            QUEUE,
            json={"file_id": artifact.id, "printer_id": printer.id},
            headers=superuser_headers,
        )

        assert await dispatch_next(lambda _: provider) is None

        queue = await api.get(QUEUE, headers=superuser_headers)
        job = next(row for row in queue.json() if row["id"] == queued.json()["id"])
        assert job["blocked_reason"] == "bambu_several_nozzles_unsupported"
        assert (wires, files.files) == ([], {})


class TestSend:
    @pytest.mark.parametrize(
        ("serial", "code"),
        [
            ("09400A000000001", "bambu_several_nozzles_unsupported"),
            ("31B00A000000001", "bambu_several_nozzles_unsupported"),
            ("ZZZ00A000000001", "bambu_model_unknown"),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_the_start_before_uploading(
        self, api, superuser_headers, e2e_db, monkeypatch, serial, code
    ):
        printer = _bambu(e2e_db, serial)
        artifact = _sliced_project(e2e_db)
        _, wires, files = _connected(printer, monkeypatch)

        sent = await api.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": True},
            headers=superuser_headers,
        )

        assert (sent.status_code, sent.json()["detail"]) == (409, code)
        assert (wires, files.files) == ([], {})

    @pytest.mark.asyncio
    async def test_still_uploads_to_a_machine_with_several_nozzles(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "09400A000000001")
        artifact = _sliced_project(e2e_db)
        _, _, files = _connected(printer, monkeypatch)

        sent = await api.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": False},
            headers=superuser_headers,
        )

        assert sent.status_code == 200, sent.text
        assert len(files.files) == 1

    @pytest.mark.parametrize(
        ("start", "uploads"),
        [pytest.param(True, 0, id="start"), pytest.param(False, 1, id="upload")],
    )
    @pytest.mark.asyncio
    async def test_only_a_start_needs_developer_mode(
        self, api, superuser_headers, e2e_db, monkeypatch, start, uploads
    ):
        printer = _bambu(e2e_db, "01P00A000000001")
        artifact = _sliced_project(e2e_db)
        _, _, files = _connected(
            printer, monkeypatch, panel=FakePanel(functions=SIGNED_COMMANDS_ONLY)
        )

        sent = await api.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": start},
            headers=superuser_headers,
        )

        assert (sent.status_code == 200) is not start, sent.text
        assert len(files.files) == uploads


class TestStart:
    @pytest.mark.asyncio
    async def test_refuses_a_file_on_a_machine_with_several_nozzles(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        printer = _bambu(e2e_db, "09400A000000001")
        _, wires, _ = _connected(printer, monkeypatch)

        started = await api.post(
            f"/api/v1/printers/{printer.id}/start",
            json={"remote_filename": "cube.gcode"},
            headers=superuser_headers,
        )

        assert (started.status_code, started.json()["detail"]) == (
            409,
            "bambu_several_nozzles_unsupported",
        )
        assert wires == []


class TestRead:
    @pytest.mark.asyncio
    async def test_says_why_a_printer_cannot_start_prints(
        self, api, superuser_headers, e2e_db
    ):
        printer = _bambu(e2e_db, "31B00A000000001")

        shown = await api.get(
            f"/api/v1/printers/{printer.id}", headers=superuser_headers
        )

        body = shown.json()
        assert body["detected_model"] == "Bambu Lab H2C"
        assert body["start_block"] == "bambu_several_nozzles_unsupported"
        assert body["capabilities"]["can_start"] is False
        assert body["capabilities"]["can_upload"] is True
        assert body["capabilities"]["can_cancel"] is True
