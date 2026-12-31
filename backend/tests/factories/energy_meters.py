"""Energy meters for persisted printing workflows."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlmodel import Session

from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyProvider,
    EnergyReading,
    Quantity,
)
from app.db.models.production_attempts import (
    ProductionAttempt,
    ProductionAttemptSource,
)
from app.db.models.types import PrinterProvider, PrintJobState
from tests.factories.protocols import MakePrinter

START = datetime(2026, 1, 15, 12)


MINUTE = timedelta(minutes=1)


RATES = {
    "currency": "EUR",
    "machine_per_hour": 1.65,
    "electricity_per_hour": 0.05,
    "electricity_per_kwh": 0.25,
    "material_per_kg": 20,
    "slicer_seconds": None,
    "slicer_grams": None,
}


class Meter:
    def __init__(self, session: Session, printer_id: int) -> None:
        self.session = session
        self.printer_id = printer_id

    def attempt(
        self, interval: tuple[datetime | None, datetime | None], **values: Any
    ) -> ProductionAttempt:
        start, end = interval
        row = ProductionAttempt(
            historical_job_id=1,
            ordinal=values.pop("ordinal", 1),
            printer_id=self.printer_id,
            provider=PrinterProvider.MOONRAKER,
            file_id=1,
            model_id=1,
            remote_filename="private-job.gcode",
            source=ProductionAttemptSource.VAULT,
            state=values.pop("state", PrintJobState.COMPLETED),
            progress=1,
            started_at=start,
            finished_at=end,
            **values,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def bind(self, start: datetime = START, end: datetime | None = None) -> int:
        connection = EnergyConnection(
            name="Private meter", provider=EnergyProvider.HOME_ASSISTANT
        )
        self.session.add(connection)
        self.session.flush()
        assert connection.id is not None
        row = EnergyBinding(
            connection_id=connection.id,
            connection_version=1,
            printer_id=self.printer_id,
            physical_id=f"private-plug-{connection.id}",
            energy_entity="sensor.private_counter",
            power_entity="sensor.private_power",
            started_at=start,
            ended_at=end,
        )
        self.session.add(row)
        self.session.flush()
        assert row.id is not None
        return row.id

    def reading(
        self,
        binding: int,
        at: datetime,
        value: int,
        *,
        quantity: Quantity = Quantity.ENERGY,
        epoch: int = 0,
        verified: bool = True,
        query_bounds: tuple[datetime, datetime] | None = None,
    ) -> None:
        self.session.add(
            EnergyReading(
                binding_id=binding,
                quantity=quantity,
                observed_at=at,
                requested_at=query_bounds[0] if query_bounds else None,
                received_at=query_bounds[1] if query_bounds else at,
                source_key=at.isoformat(),
                epoch=epoch,
                value=value,
                unit="Wh" if quantity is Quantity.ENERGY else "W",
                verified_time=verified,
            )
        )
        self.session.flush()


@pytest.fixture
def meter(db_session: Session, make_printer: MakePrinter) -> Meter:
    printer = make_printer()
    assert printer.id is not None
    return Meter(db_session, printer.id)
