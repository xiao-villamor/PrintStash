"""Last-line safeguards for energy collection, including concurrent binds."""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyCredential,
    EnergyProvider,
    EnergyReading,
    Quantity,
)
from tests.factories.printers import build_printer


@pytest.fixture
def connection(db_session: Session) -> EnergyConnection:
    row = EnergyConnection(provider=EnergyProvider.HOME_ASSISTANT, name="Workshop")
    db_session.add(row)
    db_session.flush()
    return row


def _bind(
    session: Session,
    connection: EnergyConnection,
    printer_id: int,
    outlet: str,
    sensor: str,
) -> EnergyBinding:
    assert connection.id is not None
    row = EnergyBinding(
        connection_id=connection.id,
        printer_id=printer_id,
        physical_id=outlet,
        power_entity=sensor,
        connection_version=1,
    )
    session.add(row)
    session.flush()
    return row


@pytest.fixture
def binding(db_session: Session, connection: EnergyConnection) -> EnergyBinding:
    printer = build_printer(db_session)
    assert printer.id is not None
    return _bind(db_session, connection, printer.id, "strip-1", "sensor.watts")


def _reading(binding: EnergyBinding) -> EnergyReading:
    assert binding.id is not None
    return EnergyReading(
        binding_id=binding.id,
        quantity=Quantity.POWER,
        observed_at=utcnow(),
        source_key="report-1",
        value=0,
        unit="W",
    )


class TestEnergy:
    def test_encrypts_credentials(
        self, db_session: Session, connection: EnergyConnection
    ) -> None:
        assert connection.id is not None
        db_session.add(
            EnergyCredential(
                connection_id=connection.id,
                endpoint="https://ha.invalid",
                token="test-token",
            )
        )
        db_session.flush()
        row = db_session.execute(
            text(
                "SELECT endpoint, token FROM energy_credentials WHERE connection_id = :id"
            ),
            {"id": connection.id},
        ).one()
        assert all(value.startswith("enc:v1:") for value in row)
        assert "test-token" not in row.token

    @pytest.mark.parametrize("collision", ["printer", "outlet", "sensor"])
    def test_refuses_duplicate_active_binding(
        self,
        db_session: Session,
        connection: EnergyConnection,
        binding: EnergyBinding,
        collision: str,
    ) -> None:
        printer_id = (
            binding.printer_id
            if collision == "printer"
            else build_printer(db_session).id
        )
        assert printer_id is not None
        with pytest.raises(IntegrityError):
            _bind(
                db_session,
                connection,
                printer_id,
                "strip-1" if collision == "outlet" else "strip-2",
                "sensor.watts" if collision == "sensor" else "sensor.other",
            )

    def test_preserves_previous_binding(
        self, db_session: Session, connection: EnergyConnection, binding: EnergyBinding
    ) -> None:
        binding.ended_at = utcnow()
        db_session.flush()
        assert binding.printer_id is not None
        replacement = _bind(
            db_session, connection, binding.printer_id, "strip-1", "sensor.watts"
        )
        assert replacement.id != binding.id
        assert db_session.get(EnergyBinding, binding.id) is binding

    def test_rejects_backwards_interval(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        binding.ended_at = binding.started_at - timedelta(seconds=1)
        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_deduplicates_reports(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        db_session.add_all([_reading(binding), _reading(binding)])
        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_preserves_zero_power(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        reading = _reading(binding)
        db_session.add(reading)
        db_session.flush()
        db_session.refresh(reading)
        assert reading.value == 0

    def test_excludes_secrets_from_audit(
        self, db_session: Session, connection: EnergyConnection
    ) -> None:
        from app.modules.administration.audit import install_audit_listeners

        install_audit_listeners()
        assert connection.id is not None
        db_session.add(
            EnergyCredential(
                connection_id=connection.id,
                endpoint="https://private-host.invalid",
                token="synthetic-private-value",
            )
        )
        db_session.flush()
        diffs = (
            db_session.execute(
                text(
                    "SELECT diff_json FROM audit_logs WHERE resource_type='energy_credentials'"
                )
            )
            .scalars()
            .all()
        )
        assert not any(
            "synthetic-private-value" in diff or "private-host" in diff
            for diff in diffs
        )

    def test_does_not_duplicate_measurements_in_audit(
        self, db_session: Session, binding: EnergyBinding
    ) -> None:
        from app.modules.administration.audit import install_audit_listeners

        install_audit_listeners()
        db_session.add(_reading(binding))
        db_session.flush()
        assert (
            db_session.execute(
                text("SELECT 1 FROM audit_logs WHERE resource_type='energy_readings'")
            ).first()
            is None
        )
