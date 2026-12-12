"""Competing administrators cannot assign one outlet across two gateways."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import User
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyHealth,
    EnergyProvider,
    EnergyWork,
)
from app.modules.printing.energy.bindings import bind
from app.schemas.energy import BindingWrite
from tests.factories import build_user
from tests.factories.printers import build_printer
from tests.factories.printing_races import race_engine as race_engine


def _candidate(session: Session, outlet: str) -> tuple[int, int, UUID]:
    actor = build_user(session, superuser=True)
    printer = build_printer(session)
    gateway = EnergyConnection(
        provider=EnergyProvider.HOME_ASSISTANT, name=f"Hub {printer.id}"
    )
    session.add(gateway)
    session.flush()
    assert gateway.id is not None and actor.id is not None and printer.id is not None
    now = utcnow()
    probe = EnergyWork(
        connection_id=gateway.id,
        actor_id=actor.id,
        connection_version=1,
        expires_at=now + timedelta(minutes=5),
        health=EnergyHealth.CONNECTED,
        selection={
            "version": 1,
            "energy_entity": "sensor.plug_energy",
            "physical_id": outlet,
        },
        result={
            "fingerprint": "device-1",
            "sensors": [
                {
                    "entity_id": "sensor.plug_energy",
                    "quantity": "energy",
                    "unit": "kWh",
                    "observed_at": now.isoformat(),
                    "value": 400000,
                    "verified_time": True,
                }
            ],
        },
        due_at=None,
    )
    session.add(probe)
    return actor.id, printer.id, probe.id


class TestBindings:
    def test_only_one_printer_claims_the_outlet(self, race_engine: Engine) -> None:
        with Session(race_engine) as session:
            requests = [_candidate(session, name) for name in ("Strip-1", "strip-1")]
            session.commit()
        ready = Barrier(2, timeout=15)

        def compete(candidate: tuple[int, int, UUID]) -> str:
            user_id, printer_id, probe_id = candidate
            with Session(race_engine) as session:
                actor = session.get(User, user_id)
                assert actor is not None
                ready.wait()
                try:
                    return bind(
                        session,
                        actor,
                        printer_id,
                        BindingWrite(probe_id=probe_id, previous_id=None),
                    ).physical_id
                except OperationError as error:
                    return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(compete, requests))
        assert sorted(outcomes) == ["energy_outlet_in_use", "strip-1"]
        with Session(race_engine) as session:
            winner = session.exec(select(EnergyBinding)).one()
            work = session.exec(
                select(EnergyWork).where(col(EnergyWork.binding_id).is_not(None))
            ).one()
            assert work.binding_id == winner.id
            assert winner.printer_id in {row[1] for row in requests}
