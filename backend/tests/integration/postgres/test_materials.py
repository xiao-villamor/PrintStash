"""Manual-save admission against real PostgreSQL row and foreign-key locks."""

import asyncio
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic

import pytest
from sqlalchemy import Engine, event, text
from sqlmodel import Session, create_engine

from app.core.errors import OperationError
from app.core.http_client import close_http_client
from app.db.migrate import run_migrations
from app.db.models import PrinterStatus, PrintJob, User
from app.db.session import SQLiteSessionFactory, override_session_factory
from app.db.url import normalize_database_url
from app.modules.printing import fleet, materials, spool_reservations, spoolman_editing
from app.schemas.fleet import QueueJobCreate
from app.schemas.materials import ManualMaterialStateUpdate, PrinterMaterialStateRead
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_printer,
    build_system_config,
    build_user,
    grant_printer_role,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server


@pytest.fixture
def pg_materials() -> Iterator[Engine]:
    url = fresh_postgres_database("manual_materials")
    run_migrations(url)
    engine = create_engine(
        normalize_database_url(url), connect_args={"options": "-c lock_timeout=10000"}
    )
    try:
        yield engine
    finally:
        engine.dispose()


def _pid(session: Session) -> int:
    return session.execute(text("SELECT pg_backend_pid()")).scalar_one()


def _wait_for_block(
    reader: Session,
    *,
    waiting: int,
    blocker: int,
    pending: Future[PrinterMaterialStateRead],
) -> None:
    deadline = monotonic() + 5
    interval = Event()
    while monotonic() < deadline and not pending.done():
        blockers = reader.execute(
            text("SELECT pg_blocking_pids(:waiting)"), {"waiting": waiting}
        ).scalar_one()
        if blocker in blockers:
            return
        interval.wait(0.01)
    pytest.fail("manual save did not wait for the other transaction")


@pytest.fixture
def tracked_inventory() -> Iterator[tuple[str, int]]:
    largest_id = 2**31 - 1
    app, state = create_app()
    spool = state.spools.pop(1)
    spool["id"] = largest_id
    spool["filament"]["id"] = largest_id
    state.spools[largest_id] = spool
    server = start_server(app)
    try:
        yield f"{server.base_url}/spoolman", largest_id
    finally:
        server.stop()


class TestManualSaveAdmission:
    def test_same_admin_can_enqueue_while_a_tracked_save_waits(
        self,
        pg_materials: Engine,
        tracked_inventory: tuple[str, int],
    ) -> None:
        spoolman_url, largest_id = tracked_inventory
        with Session(pg_materials) as setup:
            actor = build_user(setup, superuser=True)
            printer = build_printer(setup, status=PrinterStatus.READY)
            artifact = a_gcode_artifact(setup, "Concurrent enqueue")
            build_metadata(setup, artifact, filament_weight_g=60, material_type="PLA")
            build_plain_demand(setup, artifact, 60)
            build_system_config(
                setup,
                spoolman_base_url=spoolman_url,
                spoolman_enabled=True,
            )
            target = spoolman_editing.inventory_target(*spoolman_editing.read(setup))
            assert target is not None
            actor_id, printer_id, file_id = (
                int(actor.id),
                int(printer.id),
                int(artifact.id),
            )
            payload = ManualMaterialStateUpdate.model_validate(
                {
                    "mode": "merge",
                    "expected_updated_at": printer.updated_at,
                    "slots": [
                        {
                            "slot_key": "feed",
                            "label": "Feed",
                            "spool_id": largest_id,
                            "spool_filament_id": largest_id,
                            "spool_selection_target": target,
                        }
                    ],
                }
            )
            job_payload = QueueJobCreate(
                file_id=file_id,
                printer_id=printer_id,
                spool_id=largest_id,
                spool_filament_id=largest_id,
                spool_selection_target=target,
            )

        queued = Event()
        saving = Event()
        insert_job = Event()
        pids: dict[str, int] = {}

        def enqueue() -> int:
            # The observer creates its own short sessions in this writer thread.
            override_session_factory(SQLiteSessionFactory(pg_materials))
            with Session(pg_materials) as session:
                actor = session.get_one(User, actor_id)

                async def observe():
                    try:
                        return await fleet.observe_admission(
                            session,
                            actor,
                            file_id=file_id,
                            plate_index=None,
                            plan=job_payload.requested_plan(),
                            selection_target=target,
                        )
                    finally:
                        await close_http_client()

                stock = asyncio.run(observe())
                assert stock is not None
                pids["queue"] = _pid(session)

                def before_job_insert(*_args):
                    queued.set()
                    assert insert_job.wait(10)

                event.listen(session, "before_flush", before_job_insert, once=True)
                job = fleet.enqueue_job(session, job_payload, actor, stock=stock)
                assert job.printer_id == printer_id
                assert job.id is not None
                return job.id

        def save() -> PrinterMaterialStateRead:
            with Session(pg_materials) as session:
                pids["save"] = _pid(session)
                saving.set()
                return materials.replace_manual_state(
                    session, printer_id, payload, session.get_one(User, actor_id)
                )

        with ThreadPoolExecutor(max_workers=2) as pool, Session(pg_materials) as reader:
            queue = pool.submit(enqueue)
            try:
                assert queued.wait(10)
                save_result = pool.submit(save)
                assert saving.wait(10)
                _wait_for_block(
                    reader,
                    waiting=pids["save"],
                    blocker=pids["queue"],
                    pending=save_result,
                )
            finally:
                insert_job.set()
            job_id = queue.result(15)
            receipt = save_result.result(15)
            assert [(s.spool_id, s.spool_filament_id) for s in receipt.slots] == [
                (largest_id, largest_id)
            ]
            assert materials.read_material_state(reader, printer_id) == receipt
            job = reader.get_one(PrintJob, job_id)
            assert job.printer_id == printer_id
            assert (job.spool_id, job.spool_filament_id) == (largest_id, largest_id)
            assert job.spool_selection_target == target
            assert not spool_reservations.is_held(reader, job_id)

    @pytest.mark.parametrize("change", ["grant", "auth_version"])
    def test_authority_change_holding_the_row_wins_before_admission(
        self,
        pg_materials: Engine,
        change: str,
    ) -> None:
        with Session(pg_materials) as revoker, Session(pg_materials) as reader:
            actor = build_user(revoker)
            printer = build_printer(revoker)
            grant = grant_printer_role(revoker, actor, printer)
            actor_id, printer_id = int(actor.id), int(printer.id)
            original = materials.read_material_state(revoker, printer_id)
            payload = ManualMaterialStateUpdate.model_validate(
                {
                    "mode": "merge",
                    "expected_updated_at": original.updated_at,
                    "slots": [{"slot_key": "feed", "label": "Feed"}],
                }
            )
            saving = Event()
            save_pids: list[int] = []

            def save() -> PrinterMaterialStateRead:
                with Session(pg_materials) as session:
                    save_pids.append(_pid(session))
                    saving.set()
                    try:
                        return materials.replace_manual_state(
                            session,
                            printer_id,
                            payload,
                            session.get_one(User, actor_id),
                        )
                    finally:
                        assert not session.in_transaction()

            if change == "grant":
                revoker.delete(grant)
            else:
                actor.auth_version += 1
            revoker.flush()
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(save)
                try:
                    assert saving.wait(10)
                    _wait_for_block(
                        reader,
                        waiting=save_pids[0],
                        blocker=_pid(revoker),
                        pending=result,
                    )
                finally:
                    revoker.commit()
                with pytest.raises(OperationError, match="printer_permission_denied"):
                    result.result(15)
            assert materials.read_material_state(reader, printer_id) == original

    def test_authorized_operators_cannot_both_save_the_same_version(
        self,
        pg_materials: Engine,
    ) -> None:
        with Session(pg_materials) as setup:
            printer = build_printer(setup)
            first = build_user(setup)
            second = build_user(setup)
            for operator in (first, second):
                grant_printer_role(setup, operator, printer)
            printer_id, first_id, second_id = (
                int(printer.id),
                int(first.id),
                int(second.id),
            )
            expected = printer.updated_at

        start = Barrier(2, timeout=10)

        def save(actor_id: int, label: str) -> PrinterMaterialStateRead | None:
            with Session(pg_materials) as session:
                actor = session.get_one(User, actor_id)
                payload = ManualMaterialStateUpdate.model_validate(
                    {
                        "mode": "merge",
                        "expected_updated_at": expected,
                        "slots": [{"slot_key": "feed", "label": label}],
                    }
                )
                start.wait()
                try:
                    return materials.replace_manual_state(
                        session, printer_id, payload, actor
                    )
                except materials.MaterialStateError as exc:
                    assert exc.code == "material_state_changed"
                    assert not session.in_transaction()
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, (first_id, second_id), ("First", "Second")))
        winners = [receipt for receipt in results if receipt is not None]
        assert len(winners) == 1
        assert winners[0].updated_at != expected
        with Session(pg_materials) as reader:
            assert materials.read_material_state(reader, printer_id) == winners[0]
