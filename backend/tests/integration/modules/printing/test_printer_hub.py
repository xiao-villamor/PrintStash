"""Tests for PrinterHub background worker."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import event, inspect
from sqlmodel import Session, col, create_engine, select

from app.core.config import _overlay, settings
from app.core.time import ensure_utc, utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    FailureCategory,
    Job,
    JobKind,
    MaterialSlotState,
    MaterialSource,
    NotificationDelivery,
    NotificationEventType,
    Printer,
    PrinterDispatchLease,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterStatus,
    PrinterTool,
    PrintFailure,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    RestoreHoldReason,
    SpoolReservationAttempt,
    SpoolReservationFence,
    StockAttemptState,
)
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.printing import (
    dispatch_leases,
    external_artifacts,
    fleet,
    material_reports,
    printer_jobs,
    printer_reports,
    restored_jobs,
    run_reconciliation,
)
from app.modules.printing import jobs as printing_jobs
from app.modules.printing import printer_hub as printer_hub_module
from app.modules.printing.bambu_adapter import BambuLanProvider
from app.modules.printing.material_reports import record_material_report
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import ProviderError
from app.modules.printing.prusalink import PrusaLinkClient
from app.modules.printing.run_reconciliation import ReconciledJob
from app.modules.work import nudge
from app.modules.work.sources import mark_idle
from app.runtime.realtime import InProcessBus
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_file,
    build_material_slot,
    build_model,
    build_notification_channel,
    build_print_job,
    build_printer,
)
from tests.factories.printers import record_observation
from tests.factories.protocols import MakeSystemConfig
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim
from tests.fakes.printer_hub import build_hub, ready_printer
from tests.integration.modules.printing._hub_sessions import run_session

_ACTIVE_SPOOL = {
    "slot_key": "tool0",
    "label": "Moonraker active spool",
    "tool_key": "tool0",
    "state": "loaded",
    "external_spool_id": 7,
}


@contextmanager
def _capture_limit_mb(limit: int):
    """Pin `bambu_external_capture_max_mb`, which gates external capture entirely.

    Through the overlay, so every other setting (the staging path the capture
    downloads into, above all) stays the real one.
    """
    with patch.dict(_overlay, {"bambu_external_capture_max_mb": limit}):
        yield


@pytest.fixture
def printer(db_session: Session) -> Printer:
    """The printer whose snapshots these tests feed to the hub.

    `print_jobs.printer_id` is a foreign key, so a job for a printer id that does
    not exist is refused here exactly as it is in production. These tests are about
    what the hub writes when a snapshot arrives, not about the printer, but the row
    has to be real.
    """
    return build_printer(db_session, name="hub-printer")


class TestPrinterHubLifecycle:
    def test_init_creates_empty_collections(self, hub):
        assert hub.snapshots == {}
        assert hub.bus is not None
        assert hub.tasks == {}
        assert hub.stop_events == {}

    def test_add_printer_creates_task(self, hub, db_session):
        p = build_printer(db_session, name="Test", moonraker_url="http://10.0.0.1:7125")

        async def _run():
            await hub.add_printer(p.id)

        asyncio.run(_run())
        assert p.id in hub.tasks
        asyncio.run(hub.remove_printer(p.id))
        assert p.id not in hub.tasks

    def test_remove_printer_cleans_up(self, hub, db_session):
        p = build_printer(db_session, name="Test", moonraker_url="http://10.0.0.1:7125")

        async def _add():
            await hub.add_printer(p.id)

        asyncio.run(_add())
        assert p.id in hub.tasks

        async def _remove():
            await hub.remove_printer(p.id)

        asyncio.run(_remove())
        assert p.id not in hub.tasks
        assert p.id not in hub.stop_events
        assert p.id not in hub.snapshots

    def test_add_printer_is_idempotent(self, hub, db_session):
        p = build_printer(db_session, name="Test", moonraker_url="http://10.0.0.1:7125")

        async def _add():
            await hub.add_printer(p.id)
            await hub.add_printer(p.id)

        asyncio.run(_add())
        assert p.id in hub.tasks
        asyncio.run(hub.remove_printer(p.id))

    def test_run_printer_marks_offline_on_initial_query_failure(self, hub, db_session):
        from unittest.mock import patch

        p = build_printer(db_session, name="Test", moonraker_url="http://10.0.0.1:7125")
        stop = asyncio.Event()

        class FakeClient:
            async def query_status(self):
                raise RuntimeError("query blocked")

            async def subscribe_status(self, _on_status, *, stop_event=None):
                return None

        async def _run():
            async def _sleep(_seconds: float) -> None:
                stop.set()

            hub._provider_builder = lambda _printer: FakeClient()
            with (
                patch(
                    "app.modules.printing.printer_hub.asyncio.sleep", side_effect=_sleep
                ),
            ):
                await hub._run_printer(p.id, stop)

        asyncio.run(_run())
        db_session.refresh(p)
        assert p.status == PrinterStatus.OFFLINE
        assert p.last_error is not None

    def test_hub_uses_its_injected_session_factory(self, make_printer) -> None:
        """Lifecycle database access stays behind the construction seam."""
        from app.db.session import override_session_factory

        printer = make_printer()
        hub = build_hub()
        unexpected = MagicMock()
        unexpected.session.side_effect = AssertionError("global session lookup")

        async def start():
            override_session_factory(unexpected)
            try:
                await hub.start_all()
                assert set(hub.tasks) == {printer.id}
                await asyncio.wait_for(hub.tasks[printer.id], 5)
            finally:
                await hub.stop_all()

        asyncio.run(start())
        unexpected.session.assert_not_called()
        unexpected.scoped_session.assert_not_called()


class TestPrinterHubChaosReconnect:
    """Simulate the Wi-Fi-flap / dropped-socket / reboot-mid-print scenario:
    the transport dies mid-print, the worker backs off and reconnects, and
    the printer must recover to its live state without duplicating the job."""

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param({"result": ["untrusted reply"]}, id="result-list"),
            pytest.param({"result": {"status": []}}, id="status-list"),
            pytest.param({"result": {"status": None}}, id="status-null"),
            pytest.param({"result": {}}, id="absent-status"),
            pytest.param({}, id="absent-result"),
            pytest.param(
                {
                    "error": {"code": 1},
                    "result": {"status": {"webhooks": {"state": "ready"}}},
                },
                id="conflicting-error",
            ),
        ],
    )
    def test_rejects_an_invalid_initial_status_before_subscribing(
        self, hub, db_session, make_printer, monkeypatch, reply
    ):
        printer = make_printer(status=PrinterStatus.READY)
        stop = asyncio.Event()
        delays = []

        class InvalidReply:
            async def query_status(self):
                return reply

            async def subscribe_status(self, on_status, *, stop_event=None):
                pytest.fail("subscribed after an invalid reply")

        async def backoff(delay):
            delays.append(delay)
            stop.set()

        hub._provider_builder = lambda _: InvalidReply()
        monkeypatch.setattr(
            hub,
            "_request_history_after_connect",
            lambda _: pytest.fail("history requested"),
        )
        monkeypatch.setattr("app.modules.printing.printer_hub.asyncio.sleep", backoff)

        asyncio.run(hub._run_printer(printer.id, stop))

        db_session.refresh(printer)
        assert printer.status == PrinterStatus.OFFLINE
        assert printer.last_error == "provider_invalid_response"
        assert delays == [1.0]

    def test_recovers_with_fresh_status_after_an_invalid_reply(
        self, hub, db_session, make_printer, monkeypatch
    ):
        printer = make_printer(status=PrinterStatus.READY)
        stop = asyncio.Event()
        hub.snapshots[printer.id] = {"extruder": {"temperature": 190}}
        fresh = {"webhooks": {"state": "ready"}, "extruder": {"temperature": 22}}
        replies = iter([{"result": {"status": None}}, {"result": {"status": fresh}}])
        events = []

        class RecoveringClient:
            async def query_status(self):
                return next(replies)

            async def subscribe_status(self, on_status, *, stop_event=None):
                events.append("subscribed")
                stop.set()

        async def backoff(delay):
            db_session.refresh(printer)
            events.append((delay, printer.status, printer.last_error))
            assert printer.id not in hub.snapshots
            assert len(events) == 1

        async def history(printer_id):
            events.append(("history", printer_id))

        hub._provider_builder = lambda _: RecoveringClient()
        monkeypatch.setattr(hub, "_request_history_after_connect", history)
        monkeypatch.setattr("app.modules.printing.printer_hub.asyncio.sleep", backoff)

        asyncio.run(hub._run_printer(printer.id, stop))

        assert events == [
            (1.0, PrinterStatus.OFFLINE, "provider_invalid_response"),
            ("history", printer.id),
            "subscribed",
        ]
        db_session.refresh(printer)
        assert printer.status == PrinterStatus.READY
        assert printer.last_error is None
        assert hub.snapshots[printer.id]["extruder"]["temperature"] == 22

    @pytest.mark.parametrize(
        ("error", "traceback"),
        [
            pytest.param(
                ProviderError("raise3d_timeout", code="provider_timeout"),
                False,
                id="timeout",
            ),
            pytest.param(
                ProviderError("moonraker websocket disconnected"),
                False,
                id="no-reason",
            ),
            pytest.param(ConnectionResetError("reset by peer"), False, id="socket"),
            pytest.param(KeyError("state"), True, id="defect"),
        ],
    )
    def test_a_lost_connection_is_not_logged_as_a_crash(
        self, hub, db_session, make_printer, monkeypatch, caplog, error, traceback
    ):
        printer = make_printer(status=PrinterStatus.READY)
        stop = asyncio.Event()

        class LostClient:
            async def query_status(self):
                return {"result": {"status": {"webhooks": {"state": "ready"}}}}

            async def subscribe_status(self, on_status, *, stop_event=None):
                raise error

        async def backoff(delay):
            stop.set()

        hub._provider_builder = lambda _: LostClient()
        monkeypatch.setattr("app.modules.printing.printer_hub.asyncio.sleep", backoff)

        asyncio.run(hub._run_printer(printer.id, stop))

        [record] = [r for r in caplog.records if "subscribe" in r.message]
        assert (record.levelname, record.exc_info is not None) == (
            ("ERROR", True) if traceback else ("WARNING", False)
        )
        db_session.refresh(printer)
        assert printer.status == PrinterStatus.OFFLINE

    def test_the_queue_waits_for_history_before_the_status_says_ready(
        self, hub, db_session, make_printer, monkeypatch
    ):
        printer = make_printer(
            status=PrinterStatus.OFFLINE, operator_release_required=True
        )
        stop = asyncio.Event()
        ready = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}}
        takes_work = []

        class Client:
            async def query_status(self):
                return {"result": {"status": ready}}

            async def subscribe_status(self, on_status, *, stop_event=None):
                stop.set()

        write_status = hub._mark_status_db

        def observed(printer_id, status, *args):
            write_status(printer_id, status, *args)
            db_session.expire_all()
            found = fleet.printers_ready_for_work(db_session, [printer_id])
            takes_work.append((status, bool(found)))

        hub._provider_builder = lambda _: Client()
        monkeypatch.setattr(hub, "_mark_status_db", observed)

        asyncio.run(hub._run_printer(printer.id, stop))

        assert takes_work == [(PrinterStatus.READY, False)]

    def test_reconnect_after_socket_drop_mid_print_recovers_without_duplicate_job(
        self, hub, db_session
    ):
        from unittest.mock import patch

        p = build_printer(
            db_session, name="Chaos", moonraker_url="http://10.0.0.5:7125"
        )
        stop = asyncio.Event()

        printing_status = {
            "print_stats": {"state": "printing", "filename": "chaos.gcode"},
            "virtual_sdcard": {"progress": 0.3},
        }
        attempts = {"n": 0}

        class FlakyClient:
            async def query_status(self):
                return {"result": {"status": printing_status}}

            async def subscribe_status(self, on_status, *, stop_event=None):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    await on_status(printing_status)
                    raise ConnectionError("socket dropped mid-print")
                await on_status(printing_status)
                stop.set()

        sleep_calls: list[float] = []

        async def _run():
            async def _sleep(seconds: float) -> None:
                sleep_calls.append(seconds)

            hub._provider_builder = lambda _printer: FlakyClient()
            with (
                patch(
                    "app.modules.printing.printer_hub.asyncio.sleep", side_effect=_sleep
                ),
            ):
                await hub._run_printer(p.id, stop)

        asyncio.run(_run())

        db_session.refresh(p)
        assert p.status == PrinterStatus.PRINTING, "must recover, not stay offline"
        assert attempts["n"] == 2, "worker must reconnect after the dropped socket"
        assert sleep_calls == [1.0], "backoff must fire once for the one drop"

        from sqlmodel import select

        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.remote_filename == "chaos.gcode")
        ).all()
        assert len(jobs) == 1, (
            "reconnect after a mid-print drop must not duplicate the job"
        )


class TestPrinterHubMarkStatus:
    def test_an_unreachable_printer_was_not_heard_from(
        self, printer: Printer, hub, db_session: Session
    ) -> None:
        heard = printer.last_seen_at

        hub._mark_status_db(printer.id, PrinterStatus.OFFLINE, "transport error")

        db_session.refresh(printer)
        assert (printer.status, printer.last_seen_at) == (PrinterStatus.OFFLINE, heard)

    def test_advances_last_seen_without_revising_an_unchanged_status(
        self, printer: Printer, hub, db_session: Session, monkeypatch
    ) -> None:
        version = printer.updated_at
        received = version + timedelta(seconds=30)
        monkeypatch.setattr(printer_hub_module, "utcnow", lambda: received)

        hub._mark_status_db(printer.id, printer.status, printer.last_error)

        db_session.refresh(printer)
        assert printer.last_seen_at == received
        assert printer.updated_at == version

    @pytest.mark.parametrize(
        ("initial_status", "initial_error", "status", "error"),
        [
            pytest.param(
                PrinterStatus.READY, None, PrinterStatus.ERROR, "fault", id="status"
            ),
            pytest.param(
                PrinterStatus.ERROR, "first", PrinterStatus.ERROR, "second", id="error"
            ),
            pytest.param(
                PrinterStatus.READY,
                "first",
                PrinterStatus.READY,
                None,
                id="clear-error",
            ),
        ],
    )
    def test_advances_printer_version_when_status_or_error_changes(
        self,
        hub,
        db_session: Session,
        monkeypatch,
        initial_status,
        initial_error,
        status,
        error,
    ) -> None:
        printer = build_printer(
            db_session, status=initial_status, last_error=initial_error
        )
        received = printer.updated_at + timedelta(seconds=30)
        monkeypatch.setattr(printer_hub_module, "utcnow", lambda: received)

        hub._mark_status_db(printer.id, status, error)

        db_session.refresh(printer)
        assert (printer.status, printer.last_error) == (status, error)
        assert printer.updated_at == received

    @pytest.mark.parametrize(
        ("status", "error", "answered"),
        [
            pytest.param(PrinterStatus.READY, None, True, id="ready"),
            pytest.param(PrinterStatus.PRINTING, None, True, id="printing"),
            pytest.param(PrinterStatus.PAUSED, None, True, id="paused"),
            pytest.param(PrinterStatus.ERROR, None, True, id="reported-error"),
            pytest.param(PrinterStatus.ERROR, "auth: no", False, id="setup-error"),
            pytest.param(PrinterStatus.OFFLINE, "refused", False, id="offline"),
            pytest.param(PrinterStatus.UNKNOWN, None, False, id="unknown"),
        ],
    )
    def test_keeps_the_last_contact_when_the_printer_did_not_answer(
        self, hub, db_session: Session, monkeypatch, status, error, answered
    ) -> None:
        contact = datetime(2026, 1, 1, tzinfo=UTC)
        printer = build_printer(
            db_session, status=PrinterStatus.READY, last_seen_at=contact
        )
        received = contact + timedelta(hours=2)
        monkeypatch.setattr(printer_hub_module, "utcnow", lambda: received)

        hub._mark_status_db(printer.id, status, error)

        db_session.refresh(printer)
        assert ensure_utc(printer.last_seen_at) == (received if answered else contact)

    def test_ignores_status_for_a_retired_printer(
        self, hub, db_session: Session
    ) -> None:
        printer = build_printer(db_session, trashed=True)
        original = (printer.updated_at, printer.last_seen_at, printer.status)

        hub._mark_status_db(printer.id, PrinterStatus.ERROR, "retired")

        db_session.refresh(printer)
        assert (printer.updated_at, printer.last_seen_at, printer.status) == original

    def test_mark_status_updates_db(self, hub, db_session):
        p = build_printer(db_session, name="Test", moonraker_url="http://10.0.0.1:7125")
        pid = p.id

        asyncio.run(hub._mark_status(pid, PrinterStatus.PRINTING, error="nozzle clog"))
        db_session.refresh(p)
        assert p.status == PrinterStatus.PRINTING

    def test_mark_status_clears_error(self, hub, db_session):
        p = build_printer(
            db_session,
            name="Test",
            moonraker_url="http://10.0.0.1:7125",
            last_error="old error",
        )
        pid = p.id

        asyncio.run(hub._mark_status(pid, PrinterStatus.READY, error=None))
        db_session.refresh(p)
        assert p.status == PrinterStatus.READY
        assert p.last_error is None

    def test_mark_status_handles_missing_printer(self, printer: Printer, hub):
        asyncio.run(hub._mark_status(99999, PrinterStatus.OFFLINE, error="gone"))


class TestPrinterHubHandleStatus:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "provider",
        [
            PrinterProvider.FLASHFORGE,
            PrinterProvider.ULTIMAKER,
            PrinterProvider.RAISE3D,
        ],
    )
    async def test_clears_a_missing_optional_heater_in_full_polls(
        self, make_printer, hub, provider
    ):
        printer = make_printer(provider=provider)
        first = {
            "print_stats": {"state": "standby"},
            "extruder": {"temperature": 22.8, "target": 0},
            "temperature_sensor nozzle T1": {"temperature": 210, "target": 215},
        }
        if provider is PrinterProvider.FLASHFORGE:
            first["toolhead"] = {"extruder": "extruder1"}
            first["temperature_sensor chamber"] = {"temperature": 27, "target": 0}
        await hub._handle_status(printer.id, first, provider=provider)
        sink = AsyncMock()
        await hub.attach(printer.id, sink)
        await hub._handle_status(
            printer.id,
            {
                "print_stats": {"state": "standby"},
                "extruder": {"temperature": 25, "target": 0},
            },
            provider=provider,
        )
        for frame in (hub.snapshots[printer.id], sink.await_args.args[0]["data"]):
            assert frame["temperature_sensor nozzle T1"] == {
                "temperature": None,
                "target": None,
            }
            assert frame["extruder"] == {"temperature": 25, "target": 0}
            if provider is PrinterProvider.FLASHFORGE:
                assert frame["toolhead"]["extruder"] is None
                assert frame["temperature_sensor chamber"] == {
                    "temperature": None,
                    "target": None,
                }

    @pytest.mark.asyncio
    async def test_telemetry_deltas_keep_independent_observations(
        self, printer: Printer, hub
    ):
        initial = {"extruder": {"temperature": 22, "target": 0}}
        later = {"heater_bed": {"temperature": 24}, "fan": {"speed": 0}}
        sink = AsyncMock()
        await hub.attach(printer.id, sink)
        await hub._handle_status(printer.id, initial)
        await hub._handle_status(printer.id, later)

        assert sink.await_args.args[0]["data"] == later
        snapshot_sink = AsyncMock()
        await hub.attach(printer.id, snapshot_sink)
        assert snapshot_sink.await_args.args[0]["data"] == {**initial, **later}

    @pytest.mark.asyncio
    async def test_provider_outage_retires_cached_observations(
        self, printer: Printer, hub
    ):
        await hub._handle_status(printer.id, {"extruder": {"temperature": 22}})
        sink = AsyncMock()
        await hub.attach(printer.id, sink)

        await hub._provider_offline(printer.id, "fixture disconnected")

        assert sink.await_args.args[0] == {"type": "offline", "printer_id": printer.id}
        assert printer.id not in hub.snapshots

    def test_handle_status_merges_snapshot(self, printer: Printer, hub):
        status = {
            "print_stats": {"state": "printing", "filename": "test.gcode"},
            "virtual_sdcard": {"progress": 0.25, "file_size": 1234},
        }

        async def _run():
            await hub._handle_status(printer.id, status)

        asyncio.run(_run())
        snap = hub.snapshots.get(1, {})
        assert snap["print_stats"]["state"] == "printing"
        assert snap["virtual_sdcard"]["progress"] == 0.25

    @pytest.mark.asyncio
    async def test_forgets_progress_when_a_new_print_lacks_it(self, printer, hub):
        hub.snapshots[printer.id] = {
            "print_stats": {"state": "printing", "filename": "old.gcode"},
            "virtual_sdcard": {"progress": 0.8},
        }
        status = PrusaLinkClient._normalize_status(
            {}, {"state": "printing", "filename": "new.gcode"}
        )

        await hub._handle_status(printer.id, status, provider=PrinterProvider.PRUSALINK)

        snapshot = hub.snapshots[printer.id]
        assert snapshot["print_stats"]["filename"] == "new.gcode"
        assert snapshot["virtual_sdcard"]["progress"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("report", "expected"),
        [
            pytest.param({"msg": 0, "gcode_file": "old.gcode"}, None, id="full"),
            pytest.param({"msg": 1, "gcode_file": "new.gcode"}, None, id="new-file"),
            pytest.param({"msg": 1, "mc_percent": True}, None, id="boolean"),
            pytest.param({"msg": 1, "gcode_file": "old.gcode"}, 0.8, id="same-file"),
            pytest.param({"msg": 1, "bed_temper": 50}, 0.8, id="delta"),
            pytest.param(
                {"msg": 0, "gcode_file": "new.gcode", "mc_percent": 0}, 0.0, id="zero"
            ),
        ],
    )
    async def test_distinguishes_full_bambu_reports_from_updates(
        self, printer, hub, report, expected
    ):
        hub.snapshots[printer.id] = {
            "print_stats": {"state": "printing", "filename": "old.gcode"},
            "virtual_sdcard": {"progress": 0.8},
        }
        client = BambuLanProvider("printer.invalid", "TEST-SERIAL", "test-code")
        status = client._normalize_status(
            {"print": {"command": "push_status", "gcode_state": "RUNNING", **report}}
        )
        await hub._handle_status(printer.id, status, provider=PrinterProvider.BAMBU_LAN)

        assert hub.snapshots[printer.id]["virtual_sdcard"]["progress"] == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize("task", ["A", None])
    async def test_preserves_bambu_layers_across_a_display_name_delta(
        self, make_printer, hub, task
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        client = BambuLanProvider("printer.invalid", "TEST-SERIAL", "test-code")
        initial = client._normalize_status(
            {
                "print": {
                    "task_id": "A",
                    "gcode_file": "cube.gcode",
                    "layer_num": 8,
                    "total_layer_num": 120,
                    "mc_percent": 20,
                }
            }
        )
        await hub._handle_status(printer.id, initial, provider=printer.provider)
        sink = AsyncMock()
        await hub.attach(printer.id, sink)
        update = client._normalize_status(
            {"print": {"task_id": task, "subtask_name": "Cube"}}
        )
        await hub._handle_status(printer.id, update, provider=printer.provider)

        snapshot = hub.snapshots[printer.id]
        stats = snapshot["print_stats"]
        assert stats["external_current_layer"] == 8
        assert stats["external_total_layers"] == 120
        assert stats["filename"] == "cube.gcode"
        assert stats["external_display_name"] == "Cube"
        assert snapshot["virtual_sdcard"]["progress"] == 0.2
        delta = sink.await_args.args[0]["data"]["print_stats"]
        assert "external_current_layer" not in delta
        assert "external_total_layers" not in delta

    @pytest.mark.asyncio
    async def test_preserves_the_layer_when_a_wire_fraction_rounds_to_an_integer(
        self, make_printer, hub
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        for reading in (b"8", b"1.0000000000000000000001"):
            payload = (
                b'{"print":{"gcode_state":"RUNNING","gcode_file":"cube.gcode",'
                b'"task_id":"A","plate_num":2.0,"layer_num":' + reading + b"}}"
            )
            factory, _ = make_mqtt_factory(
                PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
                pushall_report=payload,
            )
            client = BambuLanProvider(
                "printer.invalid",
                "TEST-SERIAL",
                "test-code",
                mqtt_client_factory=factory,
            )
            status = (await client.query_status())["result"]["status"]
            await hub._handle_status(printer.id, status, provider=printer.provider)

        assert hub.snapshots[printer.id]["print_stats"]["external_current_layer"] == 8
        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.printer_id == printer.id)
            ).one()
            assert job.external_current_layer == 8
            assert job.external_plate_index == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "task,counters,expected",
        [
            ("old", {}, (4, 33, 40)),
            ("next", {}, (None, None, None)),
            ("next", {"external_current_layer": 0}, (None, 0, None)),
        ],
    )
    async def test_persists_bambu_counters_only_for_their_run(
        self, make_printer, hub, task, counters, expected
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        hub.snapshots[printer.id] = {
            "print_stats": {
                "state": "printing",
                "filename": "part.gcode",
                "external_task_id": "old",
                "external_plate_index": 4,
                "external_current_layer": 33,
                "external_total_layers": 40,
                "external_nozzle_diameter": 0.4,
            }
        }
        incoming = {
            "print_stats": {"state": "printing", "external_task_id": task, **counters}
        }
        await hub._handle_status(printer.id, incoming, provider=printer.provider)
        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.printer_id == printer.id)
            ).one()
            assert job.external_task_id == task
            assert job.external_nozzle_diameter == (0.4 if task == "old" else None)
            assert (
                job.external_plate_index,
                job.external_current_layer,
                job.external_total_layers,
            ) == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state", "fields"),
        [
            ("complete", {}),
            ("standby", {}),
            ("printing", {"external_task_id": "next"}),
        ],
    )
    async def test_resets_bambu_progress_for_a_repeated_filename(
        self, printer, hub, state, fields
    ):
        hub.snapshots[printer.id] = {
            "print_stats": {
                "state": state,
                "filename": "part.gcode",
                "external_task_id": "old",
            },
            "virtual_sdcard": {"progress": 1.0},
        }
        incoming = {
            "print_stats": {"state": "printing", "filename": "part.gcode", **fields}
        }
        sink = AsyncMock()
        await hub.attach(printer.id, sink)
        await hub._handle_status(
            printer.id, incoming, provider=PrinterProvider.BAMBU_LAN
        )

        assert hub.snapshots[printer.id]["virtual_sdcard"]["progress"] is None
        assert sink.await_args.args[0]["data"]["virtual_sdcard"] == {"progress": None}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state", "delta", "minutes", "speed"),
        [
            ("complete", {}, None, None),
            ("standby", {}, None, None),
            ("printing", {"task_id": "B"}, None, None),
            ("printing", {"gcode_file": "new.gcode"}, None, None),
            ("printing", {"subtask_name": "Cube"}, 17, 1.24),
            ("paused", {"task_id": "A"}, 17, 1.24),
            (
                "printing",
                {"task_id": "B", "mc_remaining_time": 0, "spd_mag": 166},
                0,
                1.66,
            ),
        ],
    )
    async def test_keeps_telemetry_with_the_bambu_job(
        self, make_printer, hub, state, delta, minutes, speed
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        hub.snapshots[printer.id] = {
            "print_stats": {
                "state": state,
                "filename": "cube.gcode",
                "external_gcode_file": "cube.gcode",
                "external_task_id": "A",
                "remaining_minutes": 17,
            },
            "gcode_move": {"speed_factor": 1.24, "extrude_factor": 0.95},
        }
        client = BambuLanProvider("printer.invalid", "TEST-SERIAL", "test-code")
        frame = client._normalize_status(
            {
                "print": {
                    "command": "push_status",
                    "msg": 1,
                    "gcode_state": "RUNNING",
                    **delta,
                }
            }
        )
        sink = AsyncMock()
        await hub.attach(printer.id, sink)
        await hub._handle_status(printer.id, frame, provider=printer.provider)

        snapshot = hub.snapshots[printer.id]
        assert snapshot["print_stats"]["remaining_minutes"] == minutes
        assert snapshot["gcode_move"] == {"speed_factor": speed, "extrude_factor": 0.95}
        changes = sink.await_args.args[0]["data"]
        if minutes == 17:
            assert "remaining_minutes" not in changes["print_stats"]
            assert "gcode_move" not in changes
        else:
            assert changes["print_stats"]["remaining_minutes"] == minutes
            assert changes["gcode_move"]["speed_factor"] == speed

    def test_handle_status_updates_existing(self, printer: Printer, hub):
        hub.snapshots[1] = {
            "print_stats": {"state": "printing", "filename": "old.gcode"},
            "virtual_sdcard": {"progress": 0.10},
        }
        status = {"virtual_sdcard": {"progress": 0.50}}

        async def _run():
            await hub._handle_status(printer.id, status)

        asyncio.run(_run())
        snap = hub.snapshots[1]
        assert snap["print_stats"]["state"] == "printing"
        assert snap["virtual_sdcard"]["progress"] == 0.50

    def test_handle_status_skips_non_dict_fields(self, printer: Printer, hub):
        status = {
            "print_stats": "not a dict",
            "virtual_sdcard": {"progress": 0.99},
        }

        async def _run():
            await hub._handle_status(printer.id, status)

        asyncio.run(_run())
        snap = hub.snapshots.get(1, {})
        assert "print_stats" not in snap
        assert "virtual_sdcard" in snap

    @pytest.mark.parametrize(
        "value",
        ["bad", object(), True, -1, 0.5, 2**31, float("inf"), 10**80],
        ids=[
            "string",
            "object",
            "bool",
            "negative",
            "fraction",
            "overflow",
            "inf",
            "large",
        ],
    )
    def test_malformed_counters_preserve_the_recorded_plate(
        self, hub, db_session, make_printer, make_print_job, a_gcode_artifact, value
    ) -> None:
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        job = make_print_job(
            a_gcode_artifact("Cube"),
            printer=printer,
            remote_filename="cube.gcode",
            state=PrintJobState.PRINTING,
            external_task_id="task-42",
            external_plate_index=4,
        )
        hub._sync_active_job_db(
            printer.id,
            "paused",
            "cube.gcode",
            0.25,
            {"external_task_id": "task-42", "external_plate_index": value},
        )
        db_session.refresh(job)
        assert job.state == PrintJobState.PAUSED
        assert job.external_plate_index == 4

    @pytest.mark.parametrize(
        "value", ["bad", object(), 10**400], ids=["string", "object", "overflow"]
    )
    def test_reported_float_is_none_for_a_value_that_is_not_a_number(
        self, value: object
    ) -> None:
        assert printer_reports.reported_float(value) is None

    def test_attach_sends_the_current_snapshot_to_a_new_client(
        self, hub: PrinterHub, db_session: Session
    ) -> None:
        websocket = MagicMock()
        websocket.send_json = AsyncMock()
        printer = build_printer(db_session)
        record_observation(db_session, printer, {"print_stats": {"state": "ready"}})

        asyncio.run(hub.attach(printer.id, websocket.send_json))

        websocket.send_json.assert_awaited_once()

    def test_attach_tolerates_a_client_that_is_already_gone(
        self, hub: PrinterHub, db_session: Session
    ) -> None:
        websocket = MagicMock()
        websocket.send_json = AsyncMock(side_effect=RuntimeError("disconnected"))
        printer = build_printer(db_session)
        record_observation(db_session, printer, {"print_stats": {"state": "ready"}})

        asyncio.run(hub.attach(printer.id, websocket.send_json))
        asyncio.run(hub.detach(printer.id, websocket.send_json))


class TestFailedStatusWrite:
    @pytest.mark.asyncio
    async def test_a_status_that_could_not_be_written_is_written_again(
        self, hub, make_printer, db_session, monkeypatch
    ):
        """The queue would start on a printer whose error never reached the row."""
        printer = make_printer(
            provider=PrinterProvider.BAMBU_LAN, status=PrinterStatus.READY
        )
        write = hub._mark_status_db

        def refuse_once(*_args):
            monkeypatch.setattr(hub, "_mark_status_db", write)
            raise RuntimeError("database is locked")

        monkeypatch.setattr(hub, "_mark_status_db", refuse_once)
        await hub._mark_status(printer.id, PrinterStatus.ERROR, error=None)

        await hub._mark_status(printer.id, PrinterStatus.ERROR, error=None)

        db_session.refresh(printer)
        assert printer.status is PrinterStatus.ERROR


class TestReadyAfterAPrint:
    @pytest.mark.parametrize("end", ["complete", "error"])
    @pytest.mark.asyncio
    async def test_the_queue_never_sees_it_ready_before_its_bed_is_held(
        self, hub, make_printer, db_session, monkeypatch, end
    ):
        """A print started at the printer has no queue claim that keeps others off."""
        printer = make_printer(
            provider=PrinterProvider.BAMBU_LAN, operator_release_required=True
        )
        write = hub._mark_status_db
        takes_work = []

        def look_after_writing(printer_id, *rest):
            write(printer_id, *rest)
            with hub._session_factory.session() as session:
                takes_work.extend(fleet.printers_ready_for_work(session, [printer_id]))

        monkeypatch.setattr(hub, "_mark_status_db", look_after_writing)

        for state in ("printing", end):
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": state, "filename": "cube.gcode"},
                    "faults": {"active": [], "maintenance": []},
                },
                provider=printer.provider,
            )

        db_session.refresh(printer)
        assert (printer.status, takes_work) == (PrinterStatus.READY, [])


class TestStateMapping:
    def test_state_map_values(self):
        from app.modules.printing.printer_reports import (
            _STATE_MAP,
            _WEBHOOK_STATE_MAP,
        )

        assert _STATE_MAP["standby"] == PrinterStatus.READY
        assert _STATE_MAP["printing"] == PrinterStatus.PRINTING
        assert _STATE_MAP["paused"] == PrinterStatus.PAUSED
        assert _STATE_MAP["error"] == PrinterStatus.ERROR
        assert _STATE_MAP["shutdown"] == PrinterStatus.OFFLINE
        assert _STATE_MAP["complete"] == PrinterStatus.READY
        assert _STATE_MAP["cancelled"] == PrinterStatus.READY
        assert _STATE_MAP["running"] == PrinterStatus.PRINTING
        assert _STATE_MAP["idle"] == PrinterStatus.READY
        assert _WEBHOOK_STATE_MAP["ready"] == PrinterStatus.READY
        assert _WEBHOOK_STATE_MAP["shutdown"] == PrinterStatus.OFFLINE
        assert _WEBHOOK_STATE_MAP["error"] == PrinterStatus.ERROR

    def test_derive_status_uses_webhook_state_when_print_stats_missing(self):
        status = {
            "webhooks": {"state": "ready", "state_message": "Printer is ready"},
            "virtual_sdcard": {"progress": 0.0},
        }
        ms_state, vault_status = printer_reports.derive_printer_status(status)
        assert ms_state == "ready"
        assert vault_status == PrinterStatus.READY

    def test_derive_status_print_stats_takes_precedence(self):
        status = {
            "print_stats": {"state": "printing"},
            "webhooks": {"state": "ready"},
        }
        assert printer_reports.derive_printer_status(status) == (
            "printing",
            PrinterStatus.PRINTING,
        )

    @pytest.mark.parametrize(
        ("klipper", "shown"),
        [
            ("shutdown", PrinterStatus.OFFLINE),
            ("error", PrinterStatus.ERROR),
            ("startup", PrinterStatus.UNKNOWN),
        ],
    )
    @pytest.mark.parametrize("print_state", ["standby", "complete", "cancelled"])
    def test_a_klipper_that_is_not_ready_never_shows_a_ready_printer(
        self, klipper: str, shown: PrinterStatus, print_state: str
    ):
        status: dict[str, dict[str, object]] = {
            "print_stats": {"state": print_state},
            "webhooks": {"state": klipper},
        }

        assert printer_reports.derive_printer_status(status) == (print_state, shown)

    def test_derive_status_unknown_state_maps_to_unknown(self):
        ms_state, vault_status = printer_reports.derive_printer_status(
            {"print_stats": {"state": "warming_up"}}
        )
        assert ms_state == "warming_up"
        assert vault_status == PrinterStatus.UNKNOWN

    def test_a_printer_that_needs_attention_shows_an_error(self):
        assert printer_reports.derive_printer_status(
            {"print_stats": {"state": "attention"}}
        ) == ("attention", PrinterStatus.ERROR)

    @pytest.mark.parametrize(
        ("provider", "faults", "shown"),
        [
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                {"active": []},
                PrinterStatus.READY,
                id="bambu-shows-only-the-last-result",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                {"active": [{"code": "0300_8003"}]},
                PrinterStatus.ERROR,
                id="bambu-fault-is-still-there",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                {},
                PrinterStatus.ERROR,
                id="bambu-says-nothing-about-faults",
            ),
            pytest.param(
                PrinterProvider.ELEGOO_CENTAURI,
                {"active": []},
                PrinterStatus.ERROR,
                id="another-maker",
            ),
        ],
    )
    def test_a_failed_print_blocks_a_bambu_only_with_a_fault(
        self, provider, faults, shown
    ):
        assert printer_reports.derive_printer_status(
            {"print_stats": {"state": "error"}, "faults": faults}, provider
        ) == ("error", shown)

    def test_derive_status_empty_snapshot_is_unknown(self):
        assert printer_reports.derive_printer_status({}) == ("", PrinterStatus.UNKNOWN)


class TestPrinterHubSyncActiveJob:
    def test_sync_circuit_breaker_bounds_repeated_failures(
        self, printer: Printer, hub, monkeypatch
    ):
        calls = 0

        def failing_sync(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("database unavailable")

        monkeypatch.setattr(hub, "_sync_active_job_db", failing_sync)

        async def _run():
            for _ in range(4):
                await hub._sync_active_job(
                    printer.id, "printing", "cube.gcode", 0.5, {}
                )

        asyncio.run(_run())
        failures, retry_after = hub._job_sync_breakers[1]
        assert calls == 3
        assert failures == 3
        assert retry_after > 0

    def test_sync_progress_is_coalesced(self, printer: Printer, hub, monkeypatch):
        calls = 0

        def successful_sync(*_args, **_kwargs):
            nonlocal calls
            calls += 1

        monkeypatch.setattr(hub, "_sync_active_job_db", successful_sync)

        async def _run():
            await hub._sync_active_job(printer.id, "printing", "cube.gcode", 0.5, {})
            await hub._sync_active_job(printer.id, "printing", "cube.gcode", 0.9, {})

        asyncio.run(_run())
        assert calls == 1

    def _setup_job(self, db_session):

        m = build_model(db_session, name="SyncTest", slug="sync-test", hash="m" * 64)

        f = build_file(
            db_session,
            m,
            path="/data/sync.gcode",
            filename="sync.gcode",
            file_type="gcode",
            version=1,
            size_bytes=100,
            sha256="n" * 64,
        )

        p = build_printer(
            db_session, name="SyncTest", moonraker_url="http://10.0.0.1:7125"
        )

        job = build_print_job(
            db_session,
            f,
            printer_id=p.id,
            remote_filename="sync.gcode",
            state=PrintJobState.STARTED,
        )
        return p.id, job

    def test_sync_writes_what_the_printer_reported(self, hub, db_session):
        pid, job = self._setup_job(db_session)

        async def _sync():
            await hub._sync_active_job(
                pid,
                "printing",
                "sync.gcode",
                0.45,
                {"state": "printing", "filename": "sync.gcode"},
            )

        asyncio.run(_sync())
        db_session.refresh(job)
        assert job.state == PrintJobState.PRINTING
        assert job.progress == pytest.approx(0.45)

    def test_identityless_report_reuses_active_vault_job_by_filename(
        self, hub, db_session
    ):
        """Provider-neutral status must not create a duplicate external row."""
        pid, job = self._setup_job(db_session)

        def _sync() -> None:
            hub._sync_active_job_db(
                pid,
                "printing",
                "sync.gcode",
                0.45,
                {"state": "printing", "filename": "sync.gcode"},
            )
            hub._sync_active_job_db(
                pid,
                "complete",
                "sync.gcode",
                1.0,
                {"state": "complete", "filename": "sync.gcode"},
            )

        _sync()

        with get_session_factory().session() as session:
            rows = session.exec(
                select(PrintJob).where(
                    PrintJob.printer_id == pid,
                    PrintJob.remote_filename == "sync.gcode",
                )
            ).all()
            assert len(rows) == 1
            assert rows[0].id == job.id
            assert rows[0].source == "vault"
            assert rows[0].state == PrintJobState.COMPLETED
            assert rows[0].progress == pytest.approx(1.0)
            assert rows[0].finished_at is not None

    @pytest.mark.parametrize(("age", "same_job"), [(1, True), (120, False)])
    @pytest.mark.parametrize("filename", ["sync.gcode", "renamed.gcode"])
    def test_bambu_plain_start_matches_only_a_recent_explicit_cache_start(
        self, hub, db_session, age, same_job, filename
    ):
        from datetime import timedelta

        from app.core.time import utcnow

        pid, job = self._setup_job(db_session)
        printer = db_session.get(Printer, pid)
        printer.provider = PrinterProvider.BAMBU_LAN
        job.started_at = utcnow() - timedelta(seconds=age)
        db_session.add_all([printer, job])
        db_session.commit()
        for state in ("printing", "complete"):
            hub._sync_active_job_db(
                pid,
                state,
                filename,
                0.5,
                {
                    "external_subtask_id": "device-assigned",
                    "external_gcode_file": "/cache/sync.gcode",
                },
            )
        db_session.refresh(job)
        assert (job.state == PrintJobState.COMPLETED) is same_job
        assert len(
            db_session.exec(select(PrintJob).where(PrintJob.printer_id == pid)).all()
        ) == (1 if same_job else 2)

    def test_native_project_subtask_closes_the_original_queued_run(
        self, hub, db_session
    ):
        pid, job = self._setup_job(db_session)
        printer = db_session.get(Printer, pid)
        printer.provider = PrinterProvider.BAMBU_LAN
        job.provider_job_id = "726543901"
        job.plate_index = 2
        db_session.add_all([printer, job])
        db_session.commit()
        for state, progress in [("printing", 0.3), ("complete", 1.0)]:
            hub._sync_active_job_db(
                pid,
                state,
                "plate_2.gcode",
                progress,
                {"external_subtask_id": "726543901"},
            )
        db_session.refresh(job)
        assert job.state == PrintJobState.COMPLETED
        assert job.external_subtask_id == "726543901"
        assert (
            len(
                db_session.exec(
                    select(PrintJob).where(PrintJob.printer_id == pid)
                ).all()
            )
            == 1
        )

    def test_sync_complete_sets_finished_at(self, hub, db_session):
        pid, job = self._setup_job(db_session)

        async def _sync():
            await hub._sync_active_job(
                pid,
                "complete",
                "sync.gcode",
                1.0,
                {"state": "complete", "filename": "sync.gcode"},
            )

        asyncio.run(_sync())
        db_session.refresh(job)
        assert job.state == PrintJobState.COMPLETED
        assert job.finished_at is not None

    def test_sync_no_filename_returns_early(self, printer: Printer, hub):
        async def _sync():
            await hub._sync_active_job(printer.id, "printing", None, 0.0, {})

        asyncio.run(_sync())

    @pytest.mark.parametrize(
        "active_state", [PrintJobState.PRINTING, PrintJobState.PAUSED]
    )
    def test_idle_without_filename_fails_an_observed_active_job(
        self, hub, db_session, active_state
    ):
        pid, job = self._setup_job(db_session)
        job.state = active_state
        db_session.add(job)
        db_session.commit()

        hub._sync_active_job_db(
            pid,
            "idle",
            None,
            0.0,
            {"state": "idle", "filename": ""},
        )

        db_session.refresh(job)
        assert job.state == PrintJobState.FAILED
        assert job.error == "provider_job_disappeared"
        assert job.finished_at is not None

    @pytest.mark.parametrize("idle_state", ["idle", "ready", "standby"])
    def test_idle_with_filename_fails_a_paused_job(self, hub, db_session, idle_state):
        pid, job = self._setup_job(db_session)
        job.state = PrintJobState.PAUSED
        db_session.add(job)
        db_session.commit()

        hub._sync_active_job_db(
            pid,
            idle_state,
            "sync.gcode",
            0.45,
            {"state": idle_state, "filename": "sync.gcode"},
        )

        db_session.refresh(job)
        assert job.state == PrintJobState.FAILED

    def test_idle_preserves_a_started_job(self, hub, db_session):
        pid, job = self._setup_job(db_session)

        hub._sync_active_job_db(
            pid,
            "idle",
            None,
            0.0,
            {"state": "idle", "filename": ""},
        )

        db_session.refresh(job)
        assert job.state == PrintJobState.STARTED

    def test_offline_status_preserves_a_paused_job(self, hub, db_session):
        pid, job = self._setup_job(db_session)
        job.state = PrintJobState.PAUSED
        db_session.add(job)
        db_session.commit()

        hub._mark_status_db(pid, PrinterStatus.OFFLINE, "connection lost")

        db_session.refresh(job)
        assert job.state == PrintJobState.PAUSED

    def test_sync_no_matching_row(self, printer: Printer, hub):
        """With printing state and no matching row, an external job is auto-created."""
        from sqlmodel import select

        from app.db.models import PrintJob, PrintJobState

        async def _sync():
            await hub._sync_active_job(
                printer.id, "printing", "ext-test.gcode", 0.5, {"state": "printing"}
            )

        asyncio.run(_sync())
        from app.db.session import get_session_factory

        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(
                    PrintJob.printer_id == 1,
                    PrintJob.remote_filename == "ext-test.gcode",
                )
            ).first()
            assert job is not None
            assert job.source == "external"
            assert job.state == PrintJobState.PRINTING
            assert job.artifact_evidence == "metadata_only"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reading,expected",
        [
            ("4", 4),
            (0, 0),
            (True, None),
            (float("inf"), None),
            (10**21, None),
            (2**31, None),
            (2.5, None),
            (-1, None),
        ],
    )
    async def test_stores_only_valid_bambu_counters(
        self, make_printer, hub, reading, expected
    ) -> None:
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        report = {
            "gcode_state": "RUNNING",
            "gcode_file": "cube.gcode",
            "task_id": "job-1",
            "plate_num": reading,
            "layer_num": reading,
            "total_layer_num": 120,
        }
        factory, _ = make_mqtt_factory(
            PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
            pushall_report={"print": report},
        )
        client = BambuLanProvider(
            "printer.invalid", "TEST-SERIAL", "test-code", mqtt_client_factory=factory
        )
        status = (await client.query_status())["result"]["status"]
        await hub._handle_status(printer.id, status, provider=printer.provider)
        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.printer_id == printer.id)
            ).one()
            assert job.external_plate_index == expected
            assert job.external_current_layer == expected
            assert job.external_total_layers == 120
            assert job.external_task_id == "job-1"

    def test_external_bambu_job_preserves_reported_identity(
        self, printer: Printer, hub
    ):
        from sqlmodel import select

        from app.db.session import get_session_factory

        stats = {
            "state": "printing",
            "filename": "plate_1.gcode",
            "external_display_name": "Benchy",
            "external_task_id": "task-42",
            "external_subtask_id": "subtask-7",
            "external_project_id": "project-3",
            "external_profile_id": "profile-2",
            "external_gcode_file": "plate_1.gcode",
            "external_plate_index": 1,
            "external_current_layer": 8,
            "external_total_layers": 120,
            "external_nozzle_diameter": 0.4,
        }

        asyncio.run(
            hub._sync_active_job(printer.id, "printing", "plate_1.gcode", 0.1, stats)
        )

        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.provider_job_id == "task-42")
            ).one()
            assert job.remote_filename == "plate_1.gcode"
            assert job.external_display_name == "Benchy"
            assert job.external_subtask_id == "subtask-7"
            assert job.external_project_id == "project-3"
            assert job.external_profile_id == "profile-2"
            assert job.external_current_layer == 8
            assert job.external_total_layers == 120
            assert job.external_nozzle_diameter == pytest.approx(0.4)

    def test_bambu_project_only_then_task_only_reuses_one_job(
        self, printer: Printer, hub
    ):
        from sqlmodel import select

        from app.db.session import get_session_factory

        hub._sync_active_job_db(
            printer.id,
            "printing",
            "plate_1.gcode",
            0.1,
            {
                "state": "printing",
                "filename": "plate_1.gcode",
                "external_project_id": "project-transition",
            },
        )
        hub._sync_active_job_db(
            printer.id,
            "printing",
            "plate_1.gcode",
            0.2,
            {
                "state": "printing",
                "filename": "plate_1.gcode",
                "external_task_id": "task-transition",
            },
        )

        with get_session_factory().session() as session:
            rows = session.exec(select(PrintJob).where(PrintJob.printer_id == 1)).all()
            assert len(rows) == 1
            assert rows[0].external_project_id == "project-transition"
            assert rows[0].external_task_id == "task-transition"
            assert rows[0].provider_job_id == "task-transition"

    def test_bambu_cross_field_identity_equality_does_not_merge(
        self, printer: Printer, hub
    ):
        from sqlmodel import select

        from app.db.session import get_session_factory

        hub._sync_active_job_db(
            printer.id,
            "printing",
            "same-file.gcode",
            0.1,
            {
                "state": "printing",
                "filename": "same-file.gcode",
                "external_project_id": "same-id",
            },
        )
        hub._sync_active_job_db(
            printer.id,
            "printing",
            "same-file.gcode",
            0.2,
            {
                "state": "printing",
                "filename": "same-file.gcode",
                "external_task_id": "same-id",
            },
        )

        with get_session_factory().session() as session:
            rows = session.exec(
                select(PrintJob).where(PrintJob.printer_id == 1).order_by(PrintJob.id)
            ).all()
            assert len(rows) == 2
            assert rows[0].external_project_id == "same-id"
            assert rows[0].external_task_id is None
            assert rows[1].external_task_id == "same-id"
            assert rows[1].external_project_id is None

    def test_bambu_conflicting_typed_identity_does_not_merge(
        self, printer: Printer, hub
    ):
        from sqlmodel import select

        from app.db.session import get_session_factory

        hub._sync_active_job_db(
            printer.id,
            "printing",
            "conflict.gcode",
            0.1,
            {
                "state": "printing",
                "filename": "conflict.gcode",
                "external_task_id": "task-stable",
                "external_project_id": "project-old",
            },
        )
        hub._sync_active_job_db(
            printer.id,
            "printing",
            "conflict.gcode",
            0.2,
            {
                "state": "printing",
                "filename": "conflict.gcode",
                "external_task_id": "task-stable",
                "external_project_id": "project-new",
            },
        )

        with get_session_factory().session() as session:
            rows = session.exec(
                select(PrintJob).where(PrintJob.printer_id == 1).order_by(PrintJob.id)
            ).all()
            assert len(rows) == 2
            assert rows[0].external_task_id == "task-stable"
            assert rows[0].external_project_id == "project-old"
            assert rows[1].external_task_id == "task-stable"
            assert rows[1].external_project_id == "project-new"

    def test_identityless_bambu_report_does_not_merge_typed_external_job(
        self, printer: Printer, hub, db_session
    ):
        printer = build_printer(
            db_session,
            name="Bambu identity guard",
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="192.0.2.11",
            bambu_serial="TEST-SERIAL-IDENTITY",
            bambu_access_code="test-code",
        )
        assert printer.id is not None

        hub._sync_active_job_db(
            printer.id,
            "printing",
            "identity.gcode",
            0.1,
            {
                "state": "printing",
                "filename": "identity.gcode",
                "external_task_id": "task-identity",
            },
        )
        hub._sync_active_job_db(
            printer.id,
            "printing",
            "identity.gcode",
            0.2,
            {"state": "printing", "filename": "identity.gcode"},
        )

        with get_session_factory().session() as session:
            rows = session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer.id)
                .order_by(PrintJob.id)
            ).all()
            assert len(rows) == 2
            assert rows[0].external_task_id == "task-identity"
            assert rows[1].external_task_id is None

    def test_concurrent_bambu_initial_callbacks_create_one_job(
        self, printer: Printer, threaded_hub_db
    ):
        from app.db.session import get_session_factory, override_session_factory

        factory = get_session_factory()
        hub = PrinterHub(
            InProcessBus(),
            session_factory=factory,
            provider_builder=ready_printer,
        )
        with get_session_factory().session() as session:
            build_printer(
                session,
                "Concurrent Bambu",
                provider=PrinterProvider.BAMBU_LAN,
                bambu_host="192.0.2.10",
                bambu_serial="TEST-SERIAL",
                bambu_access_code="test-code",
            )

        reports = [
            {
                "state": "printing",
                "filename": "concurrent.gcode",
                "external_project_id": "project-concurrent",
            },
            {
                "state": "printing",
                "filename": "concurrent.gcode",
                "external_task_id": "task-concurrent",
            },
        ]

        def reconcile(report):
            override_session_factory(factory)
            return hub._sync_active_job_db(
                printer.id, "printing", "concurrent.gcode", 0.1, report
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reconcile, reports))
        assert all(result is not None and result.capture is None for result in results)

        with get_session_factory().session() as session:
            rows = session.exec(select(PrintJob).where(PrintJob.printer_id == 1)).all()
            assert len(rows) == 1
            assert rows[0].external_project_id == "project-concurrent"
            assert rows[0].external_task_id == "task-concurrent"

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_external_bambu_gcode_is_archived_when_cache_is_available(
        self, printer: Printer, hub
    ):
        from sqlmodel import select

        from app.db.models import SENTINEL_MODEL_HASH, Model
        from app.db.session import get_session_factory

        class CaptureClient:
            async def download_artifact(self, remote_path, local_path, *, max_bytes):
                assert remote_path == "/cache/benchy.gcode"
                assert max_bytes > 0
                local_path.write_bytes(b"; generated by Bambu Studio\nG28\n")

        async def _run():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "benchy.gcode",
                        "external_display_name": "Benchy",
                        "external_task_id": "capture-task",
                        "external_gcode_file": "/cache/benchy.gcode",
                    },
                    "virtual_sdcard": {"progress": 0.2},
                },
                client=CaptureClient(),
            )
            await asyncio.gather(*list(hub._capture_tasks.values()))

        asyncio.run(_run())

        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.provider_job_id == "capture-task")
            ).one()
            model = session.get(Model, job.model_id)
            assert job.artifact_evidence == "gcode_archived"
            assert job.artifact_capture_error is None
            assert model is not None
            assert model.hash != SENTINEL_MODEL_HASH

    def test_sentinel_rows_are_created_lazily(self, db_session):
        from sqlmodel import select

        from app.db.models import (
            SENTINEL_FILE_HASH,
            SENTINEL_MODEL_HASH,
            File,
            Model,
        )
        from app.modules.printing.unattributed import ensure_unattributed_artifact

        sentinel_file = db_session.exec(
            select(File).where(File.sha256 == SENTINEL_FILE_HASH)
        ).first()
        if sentinel_file is not None:
            db_session.delete(sentinel_file)
            db_session.commit()

        sentinel_model = db_session.exec(
            select(Model).where(Model.hash == SENTINEL_MODEL_HASH)
        ).first()
        if sentinel_model is not None:
            db_session.delete(sentinel_model)
            db_session.commit()

        file_id, model_id = ensure_unattributed_artifact(db_session)

        assert file_id is not None
        assert model_id is not None
        assert db_session.get(File, file_id) is not None
        assert db_session.get(Model, model_id) is not None

    def test_external_reprint_creates_new_job(self, printer: Printer, hub):
        """A second external print of the same file must not revive the first
        (now-finished) job — it should create a fresh history row."""
        from sqlmodel import select

        from app.db.models import PrintJob, PrintJobState
        from app.db.session import get_session_factory

        def _tick(state, progress, stats):
            hub._sync_active_job_db(printer.id, state, "repeat.gcode", progress, stats)

        _tick("printing", 0.5, {"state": "printing"})
        _tick("complete", 1.0, {"state": "complete", "total_duration": 100})
        _tick("printing", 0.1, {"state": "printing"})

        with get_session_factory().session() as session:
            jobs = session.exec(
                select(PrintJob)
                .where(PrintJob.remote_filename == "repeat.gcode")
                .order_by(PrintJob.created_at.asc())  # type: ignore[attr-defined]
            ).all()
        assert len(jobs) == 2, "second print should create a new job, not revive"
        assert jobs[0].state == PrintJobState.COMPLETED
        assert jobs[0].finished_at is not None
        assert jobs[1].state == PrintJobState.PRINTING

    @pytest.mark.parametrize("disconnect", [False, True])
    def test_unnamed_completion_requires_continuous_observation(
        self, hub, db_session, disconnect
    ):
        pid, job = self._setup_job(db_session)
        asyncio.run(hub._sync_active_job(pid, "printing", "sync.gcode", 0.4, {}))
        if disconnect:
            asyncio.run(hub._provider_offline(pid, "lost connection"))
        for _ in range(2):
            asyncio.run(hub._sync_active_job(pid, "complete", None, 1.0, {}))
        db_session.refresh(job)
        assert job.state == (
            PrintJobState.PRINTING if disconnect else PrintJobState.COMPLETED
        )
        assert job.progress == (0.4 if disconnect else 1.0)
        assert len(db_session.exec(select(PrintJob)).all()) == 1

    def test_unnamed_stop_preserves_progress_from_paused_print(self, hub, db_session):
        pid, job = self._setup_job(db_session)
        asyncio.run(hub._sync_active_job(pid, "paused", "sync.gcode", 0.4, {}))
        asyncio.run(hub._sync_active_job(pid, "cancelled", None, 0, {}))
        db_session.refresh(job)
        assert job.state == PrintJobState.CANCELLED
        assert job.progress == 0.4

    def test_anonymous_completion_cannot_claim_an_unobserved_start(
        self, hub, db_session
    ):
        pid, job = self._setup_job(db_session)
        asyncio.run(hub._sync_active_job(pid, "complete", None, 1.0, {}))
        db_session.refresh(job)
        assert job.state == PrintJobState.STARTED
        assert job.finished_at is None

    def test_active_job_cache_is_used_on_repeat_tick(self, hub, db_session):
        """After the first tick, a same-filename tick hits the cache: the
        expensive filtered-select lookup runs at most once, not per tick."""
        pid, job = self._setup_job(db_session)

        select_calls = 0
        real_select = run_reconciliation.select

        def _counting_select(*args, **kwargs):
            nonlocal select_calls
            select_calls += 1
            return real_select(*args, **kwargs)

        async def _tick(state, stats):
            await hub._sync_active_job(pid, state, "sync.gcode", 0.1, stats)

        asyncio.run(_tick("printing", {"state": "printing"}))
        assert hub._runs.active_jobs[pid] == ("sync.gcode", job.id)

        run_reconciliation.select = _counting_select
        try:
            asyncio.run(_tick("printing", {"state": "printing"}))
        finally:
            run_reconciliation.select = real_select

        assert select_calls == 0, "cache hit should skip the PrintJob select"

    def test_repeated_complete_tick_does_not_duplicate(self, printer: Printer, hub):
        """A second 'complete' tick after a print finishes is idempotent — it
        must match the existing finished row, not create a duplicate."""
        from sqlmodel import select

        from app.db.models import PrintJob
        from app.db.session import get_session_factory

        def _tick(state, stats):
            hub._sync_active_job_db(printer.id, state, "once.gcode", 1.0, stats)

        _tick("printing", {"state": "printing"})
        _tick("complete", {"state": "complete", "total_duration": 50})
        _tick("complete", {"state": "complete", "total_duration": 50})

        with get_session_factory().session() as session:
            jobs = session.exec(
                select(PrintJob).where(PrintJob.remote_filename == "once.gcode")
            ).all()
        assert len(jobs) == 1

    def test_sync_no_matching_row_standby_ignored(self, printer: Printer, hub):
        """Standby state with no matching row should NOT create a job."""
        from sqlmodel import select

        from app.db.models import PrintJob

        async def _sync():
            await hub._sync_active_job(
                printer.id, "standby", "standby.gcode", 0.0, {"state": "standby"}
            )

        asyncio.run(_sync())
        from app.db.session import get_session_factory

        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(PrintJob.remote_filename == "standby.gcode")
            ).first()
            assert job is None

    @pytest.mark.parametrize(
        ("terminal_state", "expected_state"),
        [
            ("complete", PrintJobState.COMPLETED),
            ("cancelled", PrintJobState.CANCELLED),
            ("error", PrintJobState.FAILED),
        ],
    )
    def test_first_terminal_snapshot_never_leaves_a_phantom_active_job(
        self, printer: Printer, hub, terminal_state, expected_state
    ):
        """The initial row must become terminal in the same transaction."""
        from sqlmodel import select

        from app.db.models import PrintJob
        from app.db.session import get_session_factory
        from app.modules.printing.fleet_summary import fleet_summary

        asyncio.run(
            hub._sync_active_job(
                printer.id,
                terminal_state,
                "stale-terminal.gcode",
                0.0,
                {"state": terminal_state},
            )
        )

        with get_session_factory().session() as session:
            job = session.exec(
                select(PrintJob).where(
                    PrintJob.remote_filename == "stale-terminal.gcode"
                )
            ).one()
            assert job.state == expected_state
            assert job.finished_at is not None
            assert fleet_summary(session)["active_jobs"] == 0

    def test_sync_sets_error_on_failure(self, hub, db_session):
        pid, job = self._setup_job(db_session)

        async def _sync():
            await hub._sync_active_job(
                pid,
                "error",
                "sync.gcode",
                0.10,
                {
                    "state": "error",
                    "filename": "sync.gcode",
                    "message": "thermal runaway",
                },
            )

        asyncio.run(_sync())
        db_session.refresh(job)
        assert job.state == PrintJobState.FAILED
        assert job.error == "thermal runaway"
        assert (
            db_session.get_one(PrintFailure, job.id).category
            is FailureCategory.FIRMWARE_ERROR
        )
        db_session.get_one(PrintFailure, job.id).category = FailureCategory.CLOG
        db_session.commit()
        asyncio.run(_sync())
        assert db_session.get_one(PrintFailure, job.id).category is FailureCategory.CLOG

    def test_material_state_sync_reconciles_the_slot_rows(
        self, printer: Printer, db_session
    ) -> None:
        printer = build_printer(
            db_session,
            name="AMS",
            provider=PrinterProvider.BAMBU_LAN,
            host="192.0.2.50",
            serial="TEST-SERIAL",
            access_code="test-code",
        )
        assert printer.id is not None

        record_material_report(
            get_session_factory(),
            printer.id,
            [
                {},
                {
                    "slot_key": "ams:0:0",
                    "label": "Tray 1",
                    "tool_key": "tool0",
                    "state": "loaded",
                    "material_type": " PLA ",
                    "material_brand": " Brand ",
                    "color_hex": "aabbccdd",
                    "spool_id": 11,
                    "spool_name": "PLA spool",
                    "spool_filament_id": 22,
                },
                {
                    "slot_key": "ams:0:1",
                    "state": "invalid",
                    "color_hex": "not-a-color",
                    "spool_id": "not-an-int",
                    "spool_filament_id": False,
                },
            ],
            tools=[
                None,
                {},
                {"tool_key": "tool0", "label": "Nozzle", "nozzle_diameter_mm": 0.4},
                {"tool_key": "tool1", "nozzle_diameter_mm": True},
            ],
        )

        db_session.expire_all()
        slots = db_session.exec(
            select(PrinterMaterialSlot).where(
                PrinterMaterialSlot.printer_id == printer.id,
                PrinterMaterialSlot.source == MaterialSource.BAMBU_AMS,
            )
        ).all()
        assert [(row.slot_key, row.state) for row in slots] == [
            ("ams:0:0", MaterialSlotState.LOADED),
            ("ams:0:1", MaterialSlotState.UNKNOWN),
        ]
        assert slots[0].material_type == "PLA"
        assert slots[0].material_brand == "Brand"
        assert slots[0].color_hex == "#AABBCC"
        assert slots[1].color_hex is None
        assert slots[1].spool_id is None
        tools = db_session.exec(
            select(PrinterTool).where(
                PrinterTool.printer_id == printer.id,
                PrinterTool.source == MaterialSource.BAMBU_AMS,
            )
        ).all()
        assert [row.nozzle_diameter_mm for row in tools] == [0.4, None]

        record_material_report(
            get_session_factory(),
            printer.id,
            [{"slot_key": "ams:0:0", "label": "Updated", "state": "empty"}],
            tools=[{"tool_key": "tool0", "label": "Updated", "nozzle_diameter_mm": -1}],
        )
        db_session.expire_all()
        slots = db_session.exec(
            select(PrinterMaterialSlot).where(
                PrinterMaterialSlot.printer_id == printer.id,
                PrinterMaterialSlot.source == MaterialSource.BAMBU_AMS,
            )
        ).all()
        assert len(slots) == 1
        assert slots[0].label == "Updated"
        assert slots[0].state == MaterialSlotState.EMPTY
        tools = db_session.exec(
            select(PrinterTool).where(
                PrinterTool.printer_id == printer.id,
                PrinterTool.source == MaterialSource.BAMBU_AMS,
            )
        ).all()
        assert len(tools) == 1
        assert tools[0].nozzle_diameter_mm is None

        printer.provider_material_sync_enabled = False
        db_session.add(printer)
        db_session.commit()
        record_material_report(
            get_session_factory(), printer.id, [{"slot_key": "ignored"}]
        )
        record_material_report(
            get_session_factory(), 999_999, [{"slot_key": "ignored"}]
        )

    def test_refreshes_an_equivalent_provider_observation_without_revising_the_printer(
        self, printer: Printer, db_session: Session, monkeypatch
    ) -> None:
        first = printer.updated_at + timedelta(seconds=1)
        next_report = first + timedelta(seconds=1)
        monkeypatch.setattr(material_reports, "utcnow", lambda: first)
        slot = {
            "slot_key": "feed",
            "state": "loaded",
            "external_spool_id": 7,
        }
        tool = {"tool_key": "tool0", "nozzle_diameter_mm": 0.6}
        record_material_report(get_session_factory(), printer.id, [slot], [tool])
        db_session.refresh(printer)
        version = printer.updated_at
        monkeypatch.setattr(material_reports, "utcnow", lambda: next_report)

        record_material_report(
            get_session_factory(),
            printer.id,
            [{**slot, "material_type": "PLA", "color_hex": "#AABBCC"}],
            [tool],
        )

        db_session.refresh(printer)
        assert printer.updated_at == version
        [persisted_slot] = db_session.exec(select(PrinterMaterialSlot)).all()
        [persisted_tool] = db_session.exec(select(PrinterTool)).all()
        assert persisted_slot.observed_at == next_report
        assert persisted_tool.observed_at == next_report

    @pytest.mark.parametrize(
        "change",
        [
            "slot-fact",
            "tool-fact",
            "slot-add",
            "slot-remove",
            "tool-remove",
            "first-observation",
        ],
    )
    def test_revises_the_printer_for_changed_provider_material_facts(
        self,
        printer: Printer,
        db_session: Session,
        monkeypatch,
        change,
    ) -> None:
        first = printer.updated_at + timedelta(seconds=1)
        latest = first + timedelta(seconds=1)
        monkeypatch.setattr(material_reports, "utcnow", lambda: first)
        slot = {"slot_key": "feed", "state": "loaded", "external_spool_id": 7}
        tool = {"tool_key": "tool0", "nozzle_diameter_mm": 0.4}
        record_material_report(get_session_factory(), printer.id, [slot], [tool])
        slots, tools = [slot], [tool]
        if change == "slot-fact":
            slots = [{**slot, "external_spool_id": 8}]
        elif change == "tool-fact":
            tools = [{**tool, "nozzle_diameter_mm": 0.6}]
        elif change == "slot-add":
            slots = [slot, {**slot, "slot_key": "added"}]
        elif change == "slot-remove":
            slots = []
        elif change == "tool-remove":
            tools = []
        elif change == "first-observation":
            [persisted_slot] = db_session.exec(select(PrinterMaterialSlot)).all()
            persisted_slot.observed_at = None
            db_session.commit()
        monkeypatch.setattr(material_reports, "utcnow", lambda: latest)

        record_material_report(get_session_factory(), printer.id, slots, tools)

        db_session.refresh(printer)
        assert printer.updated_at == latest

    @pytest.mark.parametrize("retired", [False, True], ids=["disabled", "retired"])
    def test_ignores_material_sync_when_printer_is_ineligible(
        self, db_session: Session, retired
    ) -> None:
        printer = build_printer(
            db_session, trashed=retired, provider_material_sync_enabled=retired
        )
        version = printer.updated_at

        record_material_report(
            get_session_factory(),
            printer.id,
            [{"slot_key": "unexpected"}],
            [{"tool_key": "unexpected"}],
        )

        db_session.refresh(printer)
        assert printer.updated_at == version
        assert db_session.exec(select(PrinterMaterialSlot)).all() == []
        assert db_session.exec(select(PrinterTool)).all() == []

    @pytest.mark.parametrize("legacy", [False, True])
    def test_records_moonraker_number_without_resolving_inventory(
        self,
        hub: PrinterHub,
        printer: Printer,
        db_session: Session,
        legacy: bool,
        make_system_config: MakeSystemConfig,
    ) -> None:
        make_system_config(
            spoolman_enabled=True, spoolman_base_url="http://inventory-b"
        )
        if legacy:
            build_material_slot(
                db_session,
                printer,
                source=MaterialSource.MOONRAKER_SPOOLMAN,
                slot_key="tool0",
                spool_id=7,
                spool_name="B's old label",
                spool_filament_id=70,
                material_brand="B",
                color_hex="#FF0000",
            )
        lookup = AsyncMock(
            return_value={
                "name": "B's red spool",
                "filament": {
                    "id": 70,
                    "material": "PLA",
                    "color_hex": "FF0000",
                    "vendor": {"name": "B"},
                },
            }
        )
        with patch(
            "app.modules.printing.spoolman.SpoolmanClient.get_spool", new=lookup
        ):
            asyncio.run(
                hub._handle_status(
                    printer.id,
                    {
                        "print_stats": {"state": "standby"},
                        "material_slots": [
                            {
                                "slot_key": "tool0",
                                "label": "Moonraker active spool",
                                "tool_key": "tool0",
                                "state": "loaded",
                                "external_spool_id": 7,
                            }
                        ],
                    },
                    provider=PrinterProvider.MOONRAKER,
                )
            )

        db_session.expire_all()
        row = db_session.exec(select(PrinterMaterialSlot)).one()
        assert (row.spool_name, row.spool_filament_id, row.material_type) == (None,) * 3
        assert (row.material_brand, row.color_hex) == (None, None)
        assert row.spool_id == 7
        assert row.state == MaterialSlotState.UNKNOWN
        assert row.source == MaterialSource.MOONRAKER_SPOOLMAN
        assert (row.slot_key, row.tool_key, row.label) == (
            "tool0",
            "tool0",
            "Moonraker active spool",
        )
        assert row.observed_at is not None
        lookup.assert_not_called()

    @pytest.mark.parametrize("reference", [None, True, 0, -7, 7.5, "7"])
    def test_ignores_invalid_moonraker_reference(
        self, printer: Printer, db_session: Session, reference: object
    ) -> None:
        record_material_report(
            get_session_factory(),
            printer.id,
            [
                {
                    "slot_key": "tool0",
                    "state": "loaded",
                    "external_spool_id": reference,
                    "spool_id": 9,
                }
            ],
        )

        row = db_session.exec(select(PrinterMaterialSlot)).one()
        assert (row.spool_id, row.state) == (None, MaterialSlotState.UNKNOWN)

    def test_ignores_material_report_from_replaced_provider(
        self, printer: Printer, db_session: Session
    ) -> None:
        record_material_report(
            get_session_factory(),
            printer.id,
            [{"slot_key": "ams:0:0", "state": "loaded", "material_type": "PLA"}],
            provider=PrinterProvider.BAMBU_LAN,
        )

        assert db_session.exec(select(PrinterMaterialSlot)).all() == []

    def test_external_capture_failure_paths_are_persistent(
        self, printer: Printer, db_session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            remote_filename="external.gcode",
            source="external",
            state=PrintJobState.PRINTING,
            artifact_evidence="capture_pending",
        )
        assert job.id is not None

        with _capture_limit_mb(0):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    job.id,
                    "/cache/external.gcode",
                    MagicMock(),
                )
            )
        db_session.expire_all()
        failed = db_session.get(PrintJob, job.id)
        assert failed is not None
        assert failed.artifact_capture_error == "external_artifact_capture_disabled"
        assert (
            failed.artifact_capture_error_code == "external_artifact_capture_disabled"
        )
        assert failed.artifact_capture_error_message

        failed.artifact_evidence = "capture_pending"
        db_session.add(failed)
        db_session.commit()

        class DownloadError(RuntimeError):
            code = "download_failed"

        client = MagicMock()
        client.download_artifact = AsyncMock(side_effect=DownloadError())
        with _capture_limit_mb(1):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    job.id,
                    "/cache/external.gcode",
                    client,
                )
            )
        db_session.expire_all()
        failed = db_session.get(PrintJob, job.id)
        assert failed is not None
        assert failed.artifact_capture_error == "download_failed"
        assert failed.artifact_capture_error_code == "download_failed"
        assert failed.artifact_capture_error_message

        external_artifacts.mark_capture_failed(
            get_session_factory(), 999_999, "ignored"
        )
        failed.artifact_evidence = "metadata_only"
        db_session.add(failed)
        db_session.commit()
        external_artifacts.mark_capture_failed(get_session_factory(), job.id, "ignored")

    def test_external_capture_persists_what_it_downloaded(
        self, printer: Printer
    ) -> None:
        client = MagicMock()

        async def download(_remote: str, staged, *, max_bytes: int) -> None:
            assert max_bytes > 0
            staged.write_bytes(b"; generated")

        client.download_artifact = AsyncMock(side_effect=download)

        with (
            _capture_limit_mb(1),
            patch.object(external_artifacts, "persist_external_artifact") as persist,
        ):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    2,
                    "/cache/external.gcode",
                    client,
                )
            )

        persist.assert_called_once()

    def test_external_capture_downloads_beside_the_library(
        self, printer: Printer
    ) -> None:
        requested: list[Path] = []

        async def download(_remote: str, staged: Path, *, max_bytes: int) -> None:
            requested.append(staged)
            staged.write_bytes(b"; generated")

        client = MagicMock()
        client.download_artifact = AsyncMock(side_effect=download)

        with (
            _capture_limit_mb(1),
            patch.object(external_artifacts, "persist_external_artifact"),
        ):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    2,
                    "/cache/external.gcode",
                    client,
                )
            )

        assert requested[0].parent.parent == Path(settings.staging_dir)

    def test_external_capture_reserves_before_download(
        self, printer: Printer, db_session, monkeypatch
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Capacity capture")
        job = build_print_job(
            db_session,
            artifact,
            remote_filename="external.gcode",
            source="external",
            state=PrintJobState.PRINTING,
            artifact_evidence="capture_pending",
        )
        client = MagicMock()
        client.download_artifact = AsyncMock()
        monkeypatch.setitem(_overlay, "storage_min_free_bytes", 10**18)

        with _capture_limit_mb(1):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    job.id,
                    "/cache/external.gcode",
                    client,
                )
            )

        client.download_artifact.assert_not_awaited()
        db_session.expire_all()
        failed = db_session.get(PrintJob, job.id)
        assert failed is not None
        assert failed.artifact_capture_error_code == "storage_capacity_exceeded"

    def test_external_capture_lets_cancellation_propagate(
        self, printer: Printer
    ) -> None:
        client = MagicMock()
        client.download_artifact = AsyncMock(side_effect=asyncio.CancelledError())

        with _capture_limit_mb(1), pytest.raises(asyncio.CancelledError):
            asyncio.run(
                external_artifacts.capture_external_artifact(
                    get_session_factory(),
                    printer.id,
                    2,
                    "/cache/external.gcode",
                    client,
                )
            )

    def test_recent_ambiguous_project_rebinds_to_reported_subtask(self, db_session):
        from sqlmodel import select

        from app.core.time import utcnow
        from app.db.models import (
            DispatchResolution,
            PrintDispatchResolution,
            PrintJobState,
        )
        from app.schemas.production_costing import JobCostRates

        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        artifact = a_gcode_artifact(db_session)
        rates = JobCostRates(
            currency="USD",
            machine_per_hour=12,
            material_per_kg=None,
            slicer_seconds=3600,
            slicer_grams=None,
        )
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            provider_job_id="425809",
            plate_index=2,
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
            finished_at=utcnow(),
            production_rates=rates.model_dump(),
        )
        build_hub()._sync_active_job_db(
            printer.id,
            "printing",
            job.remote_filename,
            0.1,
            {"external_subtask_id": "425809"},
        )
        db_session.refresh(job)
        assert job.state == PrintJobState.PRINTING
        assert job.finished_at is None
        assert job.error is None
        assert job.production_cost["total"] == 12
        assert job.production_cost["estimated"] is True
        decision = db_session.exec(
            select(PrintDispatchResolution).where(
                PrintDispatchResolution.job_id == job.id
            )
        ).one()
        assert decision.resolution == DispatchResolution.REBOUND


class _RejectsFirstCommit(SQLiteSessionFactory):
    def __init__(self) -> None:
        self.rejected = False

    def session(self) -> Session:
        session = get_session_factory().session()

        def reject(_session: Session) -> None:
            if not self.rejected:
                self.rejected = True
                raise RuntimeError("commit rejected")

        event.listen(session, "before_commit", reject)
        return session


class TestProviderJobDisappearance:
    _TARGET = "stock-target"
    _FILENAME = "vanished.gcode"

    def _committed_run(
        self, session: Session, name: str, state: PrintJobState = PrintJobState.PAUSED
    ) -> tuple[int, int, int]:
        printer = build_printer(session, name=name)
        job = build_print_job(
            session,
            a_gcode_artifact(session, name),
            printer=printer,
            state=state,
            progress=0.4,
            remote_filename=self._FILENAME,
            spool_selection_target=self._TARGET,
        )
        commitment = SpoolReservationAttempt(
            job_id=job.id,
            printer_id=printer.id,
            plate_index=job.plate_index,
            selection_target=self._TARGET,
            demands_g={"7": "60"},
            state=StockAttemptState.COMMAND_PENDING,
        )
        session.add(commitment)
        session.commit()
        assert printer.id is not None
        assert job.id is not None
        assert commitment.id is not None
        return printer.id, job.id, commitment.id

    def _notify_failures(self, session: Session) -> None:
        runtime_config.set_notifications_enabled(session, True)
        build_notification_channel(session, events=[NotificationEventType.PRINT_FAILED])

    def _report_idle(self, hub: PrinterHub, printer_id: int):
        return hub._sync_active_job_db(
            printer_id, "idle", None, 0.0, {"state": "idle", "filename": ""}
        )

    def _record(self, session: Session) -> dict[str, list[dict]]:
        session.rollback()
        session.expire_all()
        return {
            model.__name__: [
                row.model_dump()
                for row in session.exec(
                    select(model).order_by(*inspect(model).primary_key)
                )
            ]
            for model in (
                PrintJob,
                ProductionAttempt,
                SpoolReservationAttempt,
                SpoolReservationFence,
                NotificationDelivery,
            )
        }

    def test_interrupted_jobs_share_one_observation_instant(
        self, hub, db_session, printer, monkeypatch
    ):
        artifact = a_gcode_artifact(db_session, "shared-instant")
        jobs = [
            build_print_job(db_session, artifact, printer=printer, state=state)
            for state in (PrintJobState.PRINTING, PrintJobState.PAUSED)
        ]
        first = datetime(2026, 1, 2, 3, 4, 5)
        ticks = (first + timedelta(seconds=n) for n in range(10))
        monkeypatch.setattr(run_reconciliation, "utcnow", lambda: next(ticks))

        self._report_idle(hub, printer.id)

        for job in jobs:
            db_session.refresh(job)
            assert job.state is PrintJobState.FAILED
            assert job.error == "provider_job_disappeared"
            assert job.finished_at == first
            assert job.updated_at == first

    def test_disappeared_job_frees_the_printer_a_restore_reserved(
        self, hub, db_session, printer
    ):
        artifact = a_gcode_artifact(db_session, "restored-run")
        build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.PRINTING
        )
        restored_jobs.hold_all(db_session)
        db_session.commit()
        assert db_session.get(PrinterDispatchLease, printer.id) is not None

        self._report_idle(hub, printer.id)

        db_session.expire_all()
        assert db_session.get(PrinterDispatchLease, printer.id) is None

    def test_idle_keeps_the_reservation_of_a_start_nobody_saw(
        self, hub, db_session, printer
    ):
        """Nothing shows whether it ran, so only the operator can end it."""
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "restored-start"),
            printer=printer,
            state=PrintJobState.STARTED,
        )
        restored_jobs.hold_all(db_session)
        db_session.commit()

        self._report_idle(hub, printer.id)

        db_session.expire_all()
        assert db_session.get_one(PrintJob, job.id).state is PrintJobState.STARTED
        assert db_session.get(PrinterDispatchLease, printer.id) is not None

    def test_execution_keeps_an_unconfirmed_end(self, hub, db_session):
        printer_id, job_id, _ = self._committed_run(db_session, "execution")

        self._report_idle(hub, printer_id)

        execution = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job_id)
        ).one()
        assert execution.state is PrintJobState.FAILED
        assert execution.error == "provider_job_disappeared"
        assert execution.observed_finished_at is None

    @pytest.mark.parametrize(
        "state", [PrintJobState.PRINTING, PrintJobState.PAUSED], ids=str
    )
    def test_settles_the_spool_commitment(self, hub, db_session, state):
        printer_id, job_id, commitment_id = self._committed_run(
            db_session, "stock", state
        )

        self._report_idle(hub, printer_id)

        db_session.expire_all()
        execution = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job_id)
        ).one()
        commitment = db_session.get_one(SpoolReservationAttempt, commitment_id)
        assert commitment.state is StockAttemptState.TERMINAL
        assert commitment.production_attempt_id == execution.id
        assert commitment.version == 2
        fence = db_session.exec(select(SpoolReservationFence)).one()
        assert (fence.spool_id, fence.invalidated) == (7, 1)

    @pytest.mark.parametrize(
        "restarted", [False, True], ids=["same-hub", "restarted-hub"]
    )
    def test_repeated_idle_report_does_not_settle_again(
        self, hub, db_session, restarted
    ):
        self._notify_failures(db_session)
        printer_id, _, _ = self._committed_run(db_session, "repeat")
        self._report_idle(hub, printer_id)
        settled = self._record(db_session)
        assert len(settled["NotificationDelivery"]) == 1
        assert len(settled["ProductionAttempt"]) == 1
        repeated_hub = build_hub() if restarted else hub

        with StatementLog().recording() as repeated:
            assert self._report_idle(repeated_hub, printer_id) is None

        writes = ("INSERT", "UPDATE", "DELETE")
        assert self._record(db_session) == settled
        assert [s.sql for s in repeated.statements if s.sql.startswith(writes)] == []

    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_concurrent_hubs_settle_the_disappearance_once(self, tmp_path, dialect):
        url = (
            fresh_postgres_database("hub_disappearance")
            if dialect == "postgres"
            else f"sqlite:///{tmp_path / 'hubs.sqlite'}"
        )
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        if dialect == "sqlite":
            event.listen(engine, "connect", _set_sqlite_pragmas)
        factory = SQLiteSessionFactory(engine)
        start = Barrier(2)

        def reconcile(printer_id: int):
            hub = PrinterHub(
                InProcessBus(),
                session_factory=factory,
                provider_builder=ready_printer,
            )
            start.wait(timeout=10)
            return self._report_idle(hub, printer_id)

        try:
            with factory.session() as session:
                self._notify_failures(session)
                printer_id, _, commitment_id = self._committed_run(session, "race")
            with ThreadPoolExecutor(max_workers=2) as executor:
                assert list(executor.map(reconcile, [printer_id] * 2)) == [None, None]
            with factory.session() as session:
                assert len(session.exec(select(NotificationDelivery)).all()) == 1
                assert len(session.exec(select(ProductionAttempt)).all()) == 1
                commitment = session.get_one(SpoolReservationAttempt, commitment_id)
                assert commitment.version == 2
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        "frame",
        [
            pytest.param(
                {"print_stats": {"state": "paused", "filename": ""}}, id="no-filename"
            ),
            pytest.param({"print_stats": {"state": ""}}, id="blank-state"),
            pytest.param({"webhooks": {"state": "startup"}}, id="startup"),
            pytest.param({"webhooks": {"state": "shutdown"}}, id="shutdown"),
            pytest.param({"virtual_sdcard": {"progress": 0.0}}, id="sparse"),
        ],
    )
    def test_transient_status_preserves_the_active_job(self, hub, db_session, frame):
        printer_id, _, _ = self._committed_run(db_session, "transient")
        before = self._record(db_session)

        asyncio.run(hub._handle_status(printer_id, frame))

        assert self._record(db_session) == before

    @pytest.fixture
    def idle_then_active(self, hub, db_session, monkeypatch) -> tuple[int, int]:
        """A job seen running after the hub settled the printer's last idle report."""
        ticks = count(100.0, 10.0)
        monkeypatch.setattr(
            printer_hub_module, "time", SimpleNamespace(monotonic=lambda: next(ticks))
        )
        self._notify_failures(db_session)
        printer_id, job_id, _ = self._committed_run(
            db_session, "idle-then-active", PrintJobState.STARTED
        )
        asyncio.run(
            hub._handle_status(
                printer_id,
                {
                    "print_stats": {"state": "standby", "filename": ""},
                    "webhooks": {"state": "ready"},
                },
                provider=PrinterProvider.MOONRAKER,
            )
        )
        job = db_session.get_one(PrintJob, job_id)
        job.state = PrintJobState.PRINTING
        db_session.add(job)
        db_session.commit()
        return printer_id, job_id

    @pytest.mark.parametrize(
        "frame",
        [
            pytest.param({"material_slots": [_ACTIVE_SPOOL]}, id="active-spool"),
            pytest.param({"extruder": {"temperature": 210.0}}, id="temperature"),
            pytest.param({"print_stats": {"run_id": "0000A1"}}, id="history-run"),
            pytest.param({"webhooks": {"state": "ready"}}, id="klippy-ready"),
        ],
    )
    def test_a_frame_without_a_job_state_preserves_the_active_job(
        self, hub, db_session, idle_then_active, frame
    ):
        printer_id, _ = idle_then_active
        before = self._record(db_session)

        asyncio.run(
            hub._handle_status(printer_id, frame, provider=PrinterProvider.MOONRAKER)
        )

        assert self._record(db_session) == before

    def test_an_active_spool_change_is_recorded_during_the_job(
        self, hub, db_session, idle_then_active
    ):
        printer_id, _ = idle_then_active

        asyncio.run(
            hub._handle_status(
                printer_id,
                {"material_slots": [_ACTIVE_SPOOL]},
                provider=PrinterProvider.MOONRAKER,
            )
        )

        slot = db_session.exec(select(PrinterMaterialSlot)).one()
        assert (slot.printer_id, slot.spool_id) == (printer_id, 7)

    def test_a_new_idle_report_ends_the_job_a_spool_change_preserved(
        self, hub, db_session, idle_then_active
    ):
        printer_id, job_id = idle_then_active

        async def report():
            for frame in (
                {"material_slots": [_ACTIVE_SPOOL]},
                {"print_stats": {"state": "standby"}},
            ):
                await hub._handle_status(
                    printer_id, frame, provider=PrinterProvider.MOONRAKER
                )

        asyncio.run(report())

        db_session.expire_all()
        job = db_session.get_one(PrintJob, job_id)
        assert (job.state, job.error) == (
            PrintJobState.FAILED,
            "provider_job_disappeared",
        )
        assert len(db_session.exec(select(NotificationDelivery)).all()) == 1

    def test_a_ready_controller_ends_the_job_when_no_print_state_is_reported(
        self, hub, db_session
    ):
        printer_id, job_id, _ = self._committed_run(db_session, "controller-only")

        asyncio.run(hub._handle_status(printer_id, {"webhooks": {"state": "ready"}}))

        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.FAILED

    def test_an_idle_report_inside_the_write_interval_is_settled_by_a_later_frame(
        self, hub, db_session, monkeypatch
    ):
        clock = SimpleNamespace(now=100.0)
        monkeypatch.setattr(
            printer_hub_module, "time", SimpleNamespace(monotonic=lambda: clock.now)
        )
        idle = {"print_stats": {"state": "standby"}}
        printer = build_printer(db_session, name="throttled-idle")
        asyncio.run(hub._handle_status(printer.id, idle))
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "throttled-idle"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        clock.now = 101.0
        asyncio.run(hub._handle_status(printer.id, idle))
        db_session.expire_all()
        assert job.state is PrintJobState.PRINTING

        clock.now = 110.0
        asyncio.run(hub._handle_status(printer.id, {"extruder": {"temperature": 25.0}}))

        db_session.expire_all()
        assert job.state is PrintJobState.FAILED

    def test_an_idle_report_that_could_not_be_saved_is_settled_by_the_next_frame(
        self, db_session
    ):
        printer_id, job_id, _ = self._committed_run(db_session, "unsaved-idle")
        factory = _RejectsFirstCommit()
        factory.rejected = True
        hub = PrinterHub(
            InProcessBus(),
            session_factory=factory,
            provider_builder=ready_printer,
        )
        asyncio.run(hub._mark_status(printer_id, PrinterStatus.READY, error=None))
        factory.rejected = False
        asyncio.run(
            hub._handle_status(printer_id, {"print_stats": {"state": "standby"}})
        )
        db_session.expire_all()
        assert factory.rejected
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.PAUSED

        asyncio.run(hub._handle_status(printer_id, {"extruder": {"temperature": 25.0}}))

        db_session.expire_all()
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.FAILED

    def test_connection_loss_preserves_the_active_job(self, hub, db_session):
        printer_id, _, _ = self._committed_run(db_session, "outage")
        before = self._record(db_session)

        asyncio.run(hub._provider_offline(printer_id, "connection lost"))

        assert self._record(db_session) == before

    def test_other_printer_retains_its_active_job(self, hub, db_session):
        idle_printer, vanished, _ = self._committed_run(db_session, "idle")
        _, other_job, other_commitment = self._committed_run(db_session, "busy")
        before = self._record(db_session)

        self._report_idle(hub, idle_printer)

        after = self._record(db_session)
        [untouched] = [r for r in after["PrintJob"] if r["id"] == other_job]
        assert untouched in before["PrintJob"]
        [reserved] = [
            r for r in after["SpoolReservationAttempt"] if r["id"] == other_commitment
        ]
        assert reserved in before["SpoolReservationAttempt"]
        assert [r["job_id"] for r in after["ProductionAttempt"]] == [vanished]

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"state": PrintJobState.QUEUED}, id="queued"),
            pytest.param({"state": PrintJobState.UPLOADING}, id="uploading"),
            pytest.param({"state": PrintJobState.STARTED}, id="started"),
            pytest.param(
                {
                    "state": PrintJobState.FAILED,
                    "error": "operator_marked_failed",
                    "finished_at": datetime(2026, 1, 1),
                },
                id="already-failed",
            ),
            pytest.param(
                {"state": PrintJobState.PAUSED, "deleted_at": datetime(2026, 1, 1)},
                id="trashed",
            ),
        ],
    )
    def test_other_job_on_the_same_printer_is_untouched(
        self, hub, db_session, overrides
    ):
        printer_id, vanished, _ = self._committed_run(db_session, "same-printer")
        other = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "neighbor"),
            printer_id=printer_id,
            **overrides,
        )
        before = other.model_dump()

        self._report_idle(hub, printer_id)

        db_session.refresh(other)
        assert other.model_dump() == before
        assert db_session.exec(select(ProductionAttempt.job_id)).all() == [vanished]

    def test_rejected_commit_leaves_settlement_retryable(self, db_session):
        self._notify_failures(db_session)
        printer_id, job_id, commitment_id = self._committed_run(db_session, "rollback")
        before = self._record(db_session)
        factory = _RejectsFirstCommit()
        hub = PrinterHub(
            InProcessBus(),
            session_factory=factory,
            provider_builder=ready_printer,
        )
        hub._runs.active_jobs[printer_id] = (self._FILENAME, job_id)
        stats = {"state": "idle", "filename": ""}

        asyncio.run(hub._sync_active_job(printer_id, "idle", None, 0.0, stats))
        assert factory.rejected
        assert self._record(db_session) == before
        assert hub._runs.active_jobs[printer_id] == (self._FILENAME, job_id)

        asyncio.run(hub._sync_active_job(printer_id, "idle", None, 0.0, stats))
        assert db_session.get_one(PrintJob, job_id).state is PrintJobState.FAILED
        commitment = db_session.get_one(SpoolReservationAttempt, commitment_id)
        assert commitment.version == 2
        assert len(db_session.exec(select(NotificationDelivery)).all()) == 1
        assert printer_id not in hub._runs.active_jobs

    def test_locks_follow_the_shared_settlement_order(self, hub, db_session):
        printer_id, _, _ = self._committed_run(db_session, "locks")

        with StatementLog().recording() as recorded:
            self._report_idle(hub, printer_id)

        sql = [" ".join(s.sql.split()) for s in recorded.statements]
        order = [
            next(i for i, statement in enumerate(sql) if statement.startswith(prefix))
            for prefix in (
                "SELECT printers.id FROM printers",
                "SELECT print_jobs.id",
                "SELECT printer_dispatch_leases.printer_id",
                "SELECT system_config.id FROM system_config",
                "UPDATE print_jobs SET",
                "UPDATE spool_reservation_attempts SET",
            )
        ]
        assert order == sorted(order)

    def test_next_print_does_not_revive_the_failed_job(self, hub, db_session, printer):
        vanished = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "next-print"),
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename=self._FILENAME,
        )
        stats = {"state": "printing", "filename": self._FILENAME}
        hub._sync_active_job_db(printer.id, "printing", self._FILENAME, 0.4, stats)
        self._report_idle(hub, printer.id)

        hub._sync_active_job_db(printer.id, "printing", self._FILENAME, 0.1, stats)

        db_session.expire_all()
        rows = db_session.exec(select(PrintJob).order_by(col(PrintJob.id))).all()
        assert [(row.source, row.state) for row in rows] == [
            ("vault", PrintJobState.FAILED),
            ("external", PrintJobState.PRINTING),
        ]
        assert rows[0].id == vanished.id


@pytest.mark.usefixtures("threaded_hub_db")
class TestWorkWaitingForADisappearedJob:
    """The queue is looked at again once the printer has lost its running job."""

    _KIND = JobKind.PRINTING_DISPATCH
    _IDLE = {"print_stats": {"state": "idle", "filename": ""}}
    _PARKED = timedelta(hours=1)
    _JUST_BEFORE_UNPARKING = _PARKED - timedelta(seconds=1)

    @pytest.fixture
    def contacted(self) -> Iterator[list[int]]:
        """Printers a dispatch reached; the simulated transport refuses them all."""
        printers: list[int] = []

        def refuse(printer: Printer):
            printers.append(printer.id)
            raise ProviderError("printer_offline", code="printer_offline")

        printing_jobs.bind_provider_builder(refuse)
        yield printers
        printing_jobs.bind_provider_builder(None)

    @pytest.fixture
    def parked_at(self, db_session, printer, contacted) -> datetime:
        """A running print, and a dispatcher that already found nothing to route."""
        printer.status = PrinterStatus.PRINTING
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "running"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        db_session.commit()
        now = utcnow()
        mark_idle(self._KIND, seconds=self._PARKED.total_seconds(), now=now)
        return now

    def _wait(self, session: Session, printer: Printer, **overrides) -> PrintJob:
        return build_print_job(
            session,
            a_gcode_artifact(session, "waiting"),
            printer=printer,
            created_at=utcnow() - timedelta(hours=1),
            **overrides,
        )

    def _pending(self, session: Session, at: datetime) -> bool:
        session.rollback()
        session.expire_all()
        return bool(printing_jobs.DispatchSource().pending(session, now=at, limit=10))

    def _states(self, session: Session) -> list[PrintJobState]:
        session.expire_all()
        return list(session.exec(select(PrintJob.state).order_by(PrintJob.id)).all())

    def test_the_waiting_job_is_pending_at_once(
        self, hub, db_session, printer, parked_at
    ):
        self._wait(db_session, printer)
        assert not self._pending(db_session, parked_at + self._JUST_BEFORE_UNPARKING)

        asyncio.run(hub._handle_status(printer.id, self._IDLE))

        assert self._pending(db_session, utcnow())
        db_session.refresh(printer)
        assert printer.status is PrinterStatus.READY
        assert self._states(db_session) == [PrintJobState.FAILED, PrintJobState.QUEUED]

    def test_only_the_waiting_job_reaches_the_printer(
        self, hub, db_session, printer, parked_at, contacted, work_engine
    ):
        waiting = self._wait(db_session, printer)

        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        work_engine.drain()

        assert contacted == [printer.id]
        db_session.expire_all()
        assert [
            (job.error, job.dispatch_attempts)
            for job in db_session.exec(select(PrintJob).order_by(PrintJob.id))
        ] == [("provider_job_disappeared", 0), ("printer_offline", 1)]
        assert waiting.state is PrintJobState.FAILED

    def test_a_repeated_idle_report_leaves_the_dispatcher_parked(
        self, hub, db_session, printer, parked_at
    ):
        self._wait(db_session, printer)
        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        reparked_at = utcnow()
        mark_idle(self._KIND, seconds=self._PARKED.total_seconds(), now=reparked_at)

        for observer in (hub, build_hub()):
            asyncio.run(observer._handle_status(printer.id, self._IDLE))

        assert not self._pending(db_session, reparked_at + self._JUST_BEFORE_UNPARKING)

    def test_a_rolled_back_reconciliation_leaves_the_dispatcher_parked(
        self, db_session, printer, parked_at
    ):
        self._wait(db_session, printer)
        factory = _RejectsFirstCommit()
        hub = PrinterHub(
            InProcessBus(),
            session_factory=factory,
            provider_builder=ready_printer,
        )
        idle = (printer.id, "idle", None, 0.0, self._IDLE["print_stats"])

        asyncio.run(hub._sync_active_job(*idle))

        assert factory.rejected
        assert not self._pending(db_session, parked_at + self._JUST_BEFORE_UNPARKING)
        assert self._states(db_session) == [
            PrintJobState.PRINTING,
            PrintJobState.QUEUED,
        ]
        asyncio.run(hub._sync_active_job(*idle))
        assert self._pending(db_session, utcnow())

    @pytest.mark.parametrize(
        "frame",
        [
            pytest.param({"webhooks": {"state": "shutdown"}}, id="shutdown"),
            pytest.param({"print_stats": {"state": "paused"}}, id="no-filename"),
        ],
    )
    def test_an_unconfirmed_disappearance_leaves_the_dispatcher_parked(
        self, hub, db_session, printer, parked_at, frame
    ):
        self._wait(db_session, printer)

        asyncio.run(hub._handle_status(printer.id, frame))

        assert not self._pending(db_session, parked_at + self._JUST_BEFORE_UNPARKING)

    def test_an_offline_printer_leaves_the_dispatcher_parked(
        self, hub, db_session, printer, parked_at
    ):
        self._wait(db_session, printer)

        asyncio.run(hub._provider_offline(printer.id, "connection lost"))

        assert not self._pending(db_session, parked_at + self._JUST_BEFORE_UNPARKING)

    @pytest.mark.parametrize("target", ["same-printer", "another-printer"])
    @pytest.mark.parametrize(
        "state", [PrintJobState.UPLOADING, PrintJobState.STARTED], ids=str
    )
    def test_the_wake_does_not_reach_a_printer_being_started(
        self,
        hub,
        db_session,
        printer,
        parked_at,
        contacted,
        work_engine,
        state,
        target,
    ):
        destination = (
            printer
            if target == "same-printer"
            else build_printer(db_session, status=PrinterStatus.READY)
        )
        self._wait(db_session, destination)
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "starting"),
            printer=destination,
            state=state,
            start_confirmed_at=utcnow() if state is PrintJobState.STARTED else None,
        )

        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        work_engine.drain()

        assert contacted == []
        assert self._states(db_session) == [
            PrintJobState.FAILED,
            PrintJobState.QUEUED,
            state,
        ]

    @pytest.mark.parametrize("blocker", ["unknown-outcome", "offline"])
    def test_a_printer_that_cannot_take_work_is_checked_once(
        self, hub, db_session, printer, parked_at, contacted, work_engine, blocker
    ):
        waiting = self._wait(db_session, printer)
        if blocker == "offline":
            waiting.printer_id = build_printer(
                db_session, status=PrinterStatus.OFFLINE
            ).id
        else:
            unresolved = build_print_job(
                db_session,
                a_gcode_artifact(db_session, "unresolved"),
                printer=printer,
                state=PrintJobState.FAILED,
                error=dispatch_leases.OUTCOME_UNKNOWN,
                finished_at=utcnow(),
            )
            assert dispatch_leases.acquire(db_session, printer.id, unresolved.id)
        db_session.commit()

        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        work_engine.drain()

        assert contacted == []
        assert not self._pending(db_session, utcnow())
        assert self._states(db_session)[:2] == [
            PrintJobState.FAILED,
            PrintJobState.QUEUED,
        ]
        dispatches = db_session.exec(select(Job).where(Job.kind == self._KIND)).all()
        assert len(dispatches) == 1

    def test_a_held_restored_job_needs_no_dispatcher(
        self, hub, db_session, printer, parked_at, contacted, work_engine
    ):
        waiting = self._wait(
            db_session, printer, hold_reason=RestoreHoldReason.RESTORED
        )

        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        work_engine.drain()

        assert contacted == []
        db_session.expire_all()
        assert waiting.state is PrintJobState.QUEUED
        assert waiting.hold_reason is RestoreHoldReason.RESTORED
        assert db_session.exec(select(Job).where(Job.kind == self._KIND)).all() == []

    def test_an_empty_queue_needs_no_dispatcher(
        self, hub, db_session, printer, parked_at, work_engine
    ):
        asyncio.run(hub._handle_status(printer.id, self._IDLE))
        work_engine.drain()

        assert db_session.exec(select(Job).where(Job.kind == self._KIND)).all() == []

    def test_a_disappearance_during_a_fruitless_pass_is_not_missed(
        self, hub, db_session, printer, parked_at, contacted, work_engine, monkeypatch
    ):
        self._wait(db_session, printer)
        claim = printer_jobs._claim_next_sync
        claims = []

        def lose_the_running_job(*args):
            claimed = claim(*args)
            claims.append(claimed)
            if len(claims) == 1:
                hub._sync_active_job_db(printer.id, "idle", None, 0.0, {})
                hub._mark_status_db(printer.id, PrinterStatus.READY, None)
            return claimed

        monkeypatch.setattr(printer_jobs, "_claim_next_sync", lose_the_running_job)
        mark_idle(self._KIND, seconds=0, now=parked_at)

        nudge(self._KIND)
        work_engine.drain()

        assert claims[0] is None
        assert contacted == [printer.id]


class TestGetHubDependency:
    def test_get_hub_from_app_state(self, hub, monkeypatch):
        """get_hub FastAPI dependency resolves hub from app.state."""
        from fastapi import Depends, FastAPI
        from fastapi.testclient import TestClient

        from app.bootstrap.dependencies import get_hub

        test_app = FastAPI()
        test_app.state.printer_hub = hub

        @test_app.get("/test")
        def endpoint(h=Depends(get_hub)):
            return {"type": type(h).__name__}

        tc = TestClient(test_app)
        resp = tc.get("/test")
        assert resp.json()["type"] == "PrinterHub"


class TestWorkshopObservations:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("run_path", "sparse"), [("same", False), ("same", True), ("reused", False)]
    )
    async def test_observations_preserve_receipt_order(
        self, hub, make_printer, monkeypatch, run_path, sparse
    ):
        printer = make_printer()
        entered = asyncio.Event()
        release = asyncio.Event()
        mark_status = hub._mark_status

        async def hold_first(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            await mark_status(*args, **kwargs)

        monkeypatch.setattr(hub, "_mark_status", hold_first)
        initial = {
            "print_stats": {
                "state": "printing",
                "filename": "old.gcode",
                "run_id": "old",
            },
            "virtual_sdcard": {"progress": 0.25},
        }
        if not sparse:
            initial["print_stats"]["remaining_minutes"] = 20
        old = asyncio.create_task(hub._handle_status(printer.id, initial))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            if run_path == "reused":
                await hub._handle_status(
                    printer.id,
                    {
                        "print_stats": {
                            "state": "printing",
                            "filename": "other.gcode",
                            "run_id": "other",
                        },
                        "virtual_sdcard": {"progress": 0.09},
                    },
                )
            newer = {
                "print_stats": {
                    "state": "printing",
                    "filename": "old.gcode",
                    "run_id": "old",
                    "remaining_minutes": 5,
                },
            }
            if sparse:
                newer["print_stats"] = {"remaining_minutes": 5}
            else:
                newer["virtual_sdcard"] = {"progress": 0.75}
            await hub._handle_status(printer.id, newer)
            latest = hub.live_print_observations[printer.id]
        finally:
            release.set()
            await old

        observed = hub.live_print_observations[printer.id]
        assert observed.progress == (0.25 if sparse else 0.75)
        assert observed.estimated_finish_at == latest.estimated_finish_at
        assert observed.observed_at == latest.observed_at

    @pytest.mark.asyncio
    @pytest.mark.parametrize("newer_confirms", [False, True])
    async def test_observation_follows_newest_successful_reconciliation(
        self, hub, make_printer, monkeypatch, newer_confirms
    ):
        printer = make_printer()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def reconcile(_printer, _state, _name, progress, _stats):
            if progress == 0.25:
                entered.set()
                await release.wait()
                return ReconciledJob(active_job_id=1, capture=None)
            if newer_confirms:
                return ReconciledJob(active_job_id=2, capture=None)
            return None

        monkeypatch.setattr(hub, "_sync_active_job", reconcile)

        async def report(progress):
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": "printing", "filename": "run.gcode"},
                    "virtual_sdcard": {"progress": progress},
                },
            )

        older = asyncio.create_task(report(0.25))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            await report(0.75)
        finally:
            release.set()
            await older

        observed = hub.live_print_observations[printer.id]
        assert observed.progress == 0.75
        assert observed.job_id == (2 if newer_confirms else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("removed", [False, True])
    async def test_retired_connection_cannot_publish_reconciliation(
        self, hub, make_printer, monkeypatch, removed
    ):
        printer = make_printer()
        entered = asyncio.Event()
        release = asyncio.Event()
        first_connection = object()
        hub._status_connections[printer.id] = first_connection

        async def reconcile(_printer, _state, _name, progress, _stats):
            if progress == 0.25:
                entered.set()
                await release.wait()
                return ReconciledJob(active_job_id=1, capture=None)
            return ReconciledJob(active_job_id=2, capture=None)

        monkeypatch.setattr(hub, "_sync_active_job", reconcile)

        async def report(progress, connection):
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": "printing", "filename": "run.gcode"},
                    "virtual_sdcard": {"progress": progress},
                },
                connection=connection,
            )

        old = asyncio.create_task(report(0.25, first_connection))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            if removed:
                await hub.remove_printer(printer.id)
            else:
                await hub._provider_offline(printer.id, "connection_lost")
            assert printer.id not in hub.live_print_observations
            current_connection = object()
            hub._status_connections[printer.id] = current_connection
            await report(0.75, current_connection)
        finally:
            release.set()
            await old

        await report(0.45, first_connection)
        observed = hub.live_print_observations[printer.id]
        assert observed.progress == 0.75
        assert observed.job_id == 2


class TestWorkshopPolling:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "provider", [PrinterProvider.PRUSALINK, PrinterProvider.OCTOPRINT]
    )
    async def test_poll_cycles_retain_confirmed_job(
        self, hub, db_session, make_printer, monkeypatch, provider
    ):
        printer = make_printer(provider=provider)
        artifact = build_file(
            db_session, build_model(db_session), filename="check.gcode"
        )
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        stop = asyncio.Event()
        clock = 100.0
        monkeypatch.setattr(
            printer_hub_module, "time", SimpleNamespace(monotonic=lambda: clock)
        )
        reported = {"print_stats": {"state": "printing", "filename": "check.gcode"}}
        attribution = []

        class PollClient:
            async def query_status(self):
                return {"result": {"status": reported}}

            async def subscribe_status(self, on_status, *, stop_event):
                nonlocal clock
                await on_status(reported)
                attribution.append(hub.live_print_observations[printer.id].job_id)
                clock += 2
                if len(attribution) == 3:
                    stop_event.set()

        hub._provider_builder = lambda _printer: PollClient()
        await run_session(hub, printer.id, connections=3, stop=stop)

        assert attribution == [job.id] * 3
        assert printer.id not in hub.live_print_observations

    @pytest.mark.asyncio
    async def test_polling_transport_loss_clears_observation(
        self, hub, make_printer, monkeypatch
    ):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        stop = asyncio.Event()
        reported = {"print_stats": {"state": "printing", "filename": "check.gcode"}}
        cycles = 0

        class PollClient:
            async def query_status(self):
                return {"result": {"status": reported}}

            async def subscribe_status(self, on_status, *, stop_event):
                nonlocal cycles
                cycles += 1
                await on_status(reported)
                if cycles == 2:
                    raise ConnectionError("poll connection lost")

        async def stop_after_disconnect(_seconds):
            assert printer.id not in hub.live_print_observations
            stop.set()

        hub._provider_builder = lambda _printer: PollClient()
        monkeypatch.setattr(printer_hub_module.asyncio, "sleep", stop_after_disconnect)
        await run_session(hub, printer.id, connections=2, stop=stop)

        assert cycles == 2
        assert printer.id not in hub.snapshots

    @pytest.mark.asyncio
    async def test_retired_poll_cannot_confirm_into_retained_run(
        self, hub, make_printer, monkeypatch
    ):
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        stop = asyncio.Event()
        entered = asyncio.Event()
        release = asyncio.Event()
        reported = {
            "print_stats": {
                "state": "printing",
                "filename": "check.gcode",
                "run_id": "same",
            },
            "virtual_sdcard": {"progress": 0.3},
        }
        later = {**reported, "virtual_sdcard": {"progress": 0.4}}
        cycles = 0
        result = []
        pending = None

        async def reconcile(_printer, _state, _name, progress, _stats):
            if progress == 0.4:
                entered.set()
                await release.wait()
                return ReconciledJob(active_job_id=2, capture=None)
            if cycles == 0:
                return ReconciledJob(active_job_id=1, capture=None)
            return None

        class PollClient:
            async def query_status(self):
                return {"result": {"status": reported}}

            async def subscribe_status(self, on_status, *, stop_event):
                nonlocal cycles, pending
                cycles += 1
                if cycles == 1:
                    pending = asyncio.create_task(on_status(later))
                    await asyncio.wait_for(entered.wait(), timeout=10)
                else:
                    release.set()
                    await pending
                    result.append(hub.live_print_observations[printer.id])
                    stop_event.set()

        hub._provider_builder = lambda _printer: PollClient()
        monkeypatch.setattr(hub, "_sync_active_job", reconcile)
        try:
            await run_session(hub, printer.id, connections=2, stop=stop)
        finally:
            release.set()
            if pending is not None:
                await pending

        assert result[0].job_id == 1
        assert result[0].progress == 0.3

    @pytest.mark.asyncio
    async def test_octoprint_elapsed_rollback_excludes_the_previous_job(
        self, hub, make_printer, monkeypatch
    ):
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        stop = asyncio.Event()
        frames = (
            (100.0, 650, 0.75),
            (102.0, 4, 0.02),
            (106.0, 8, 0.03),
            (112.0, 14, 0.04),
        )
        cycle = 0
        observed = []
        reconciled = []
        monkeypatch.setattr(
            printer_hub_module,
            "time",
            SimpleNamespace(monotonic=lambda: frames[cycle][0]),
        )

        def reconcile(_printer, _state, _name, _progress, stats):
            elapsed = stats["print_duration"]
            reconciled.append(elapsed)
            job_id = 2 if elapsed == 14 else 1
            return ReconciledJob(active_job_id=job_id, capture=None)

        monkeypatch.setattr(hub, "_sync_active_job_db", reconcile)

        class PollClient:
            async def query_status(self):
                _, elapsed, progress = frames[cycle]
                return {
                    "result": {
                        "status": {
                            "print_stats": {
                                "state": "printing",
                                "filename": "same.gcode",
                                "print_duration": elapsed,
                            },
                            "virtual_sdcard": {"progress": progress},
                        }
                    }
                }

            async def subscribe_status(self, on_status, *, stop_event):
                nonlocal cycle
                payload = await self.query_status()
                await on_status(payload["result"]["status"])
                observed.append(hub.live_print_observations[printer.id])
                if cycle == len(frames) - 1:
                    stop_event.set()
                else:
                    cycle += 1

        hub._provider_builder = lambda _printer: PollClient()
        await run_session(hub, printer.id, connections=4, stop=stop)

        assert reconciled == [650, 8, 14]
        assert [row.progress for row in observed] == [frame[2] for frame in frames]
        assert [row.job_id for row in observed] == [1, None, None, 2]

    @pytest.mark.asyncio
    async def test_prusalink_new_run_id_retires_prior_job_before_reconciliation(
        self, hub, db_session, make_printer, monkeypatch
    ):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        artifact = build_file(
            db_session, build_model(db_session), filename="same.gcode"
        )
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            provider_job_id="900",
        )
        stop = asyncio.Event()
        run = 900
        observed = []
        monkeypatch.setattr(
            printer_hub_module,
            "time",
            SimpleNamespace(monotonic=lambda: 100.0 + 2 * (run - 900)),
        )

        class PollClient:
            async def query_status(self):
                return {
                    "result": {
                        "status": {
                            "print_stats": {
                                "state": "printing",
                                "filename": "same.gcode",
                                "run_id": str(run),
                            },
                            "virtual_sdcard": {
                                "progress": 0.75 if run == 900 else 0.02
                            },
                        }
                    }
                }

            async def subscribe_status(self, on_status, *, stop_event):
                nonlocal run
                payload = await self.query_status()
                await on_status(payload["result"]["status"])
                observed.append(hub.live_print_observations[printer.id])
                if run == 900:
                    run = 901
                else:
                    stop_event.set()

        hub._provider_builder = lambda _printer: PollClient()
        await run_session(hub, printer.id, connections=2, stop=stop)

        assert [row.progress for row in observed] == [0.75, 0.02]
        assert [row.job_id for row in observed] == [job.id, None]


class TestSubscriptionHandoff:
    @pytest.mark.asyncio
    async def test_another_hub_reacquires_a_released_subscription(
        self, db_session, tmp_path, monkeypatch
    ):
        from app.core.config import ProcessRole

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        monkeypatch.setitem(_overlay, "db_url", "postgresql://localhost/test")
        monkeypatch.setitem(_overlay, "process_role", ProcessRole.API)
        monkeypatch.setitem(_overlay, "shared_storage", True)
        printer = build_printer(db_session)
        entered = asyncio.Queue()

        async def connected(self, printer_id, stop):
            await entered.put(self)
            await stop.wait()

        monkeypatch.setattr(PrinterHub, "_run_printer", connected)
        first, second = build_hub(), build_hub()
        try:
            await first.start_all()
            assert await asyncio.wait_for(entered.get(), 5) is first
            await second.start_all()
            assert printer.id not in second.tasks
            await first.stop_all()
            await second.reconcile()
            assert await asyncio.wait_for(entered.get(), 5) is second
        finally:
            await first.stop_all()
            await second.stop_all()
