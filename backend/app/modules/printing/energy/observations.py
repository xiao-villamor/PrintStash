"""Convert stored meter observations into the inputs shared by attribution and alerts."""

from app.db.models.energy import EnergyBinding, EnergyReading

from . import attribution as engine


def binding_from_row(row: EnergyBinding) -> engine.Binding:
    assert row.id is not None
    return engine.Binding(
        id=row.id,
        printer_id=row.printer_id,
        connection_id=row.connection_id,
        connection_version=row.connection_version,
        physical_id=row.physical_id,
        started_at=row.started_at,
        ended_at=row.ended_at,
        energy_entity=row.energy_entity,
        power_entity=row.power_entity,
        derived=row.derived,
        confirmed_total=row.confirmed_total,
        cadence_s=row.cadence_s,
        publication_s=row.publication_s,
        max_power_w=row.max_power_w,
    )


def reading_from_row(row: EnergyReading) -> engine.Reading:
    assert row.id is not None
    return engine.Reading(
        id=row.id,
        binding_id=row.binding_id,
        quantity=engine.Quantity(row.quantity.value),
        observed_at=row.observed_at,
        received_at=row.received_at,
        source_key=row.source_key,
        epoch=row.epoch,
        value=row.value,
        unit=row.unit,
        resolution=row.resolution,
        verified_time=row.verified_time,
        requested_at=row.requested_at,
    )
