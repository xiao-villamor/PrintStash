"""Map closed volume evidence to Metadata without certifying legacy scalars."""

from printstash_core.mesh.measurements import (
    VolumeLegacyUnassessed,
    VolumeMeasured,
    VolumeMeasurement,
    VolumeMethod,
    VolumeNotCalculated,
    VolumeState,
    VolumeUnavailable,
    volume_value,
)

from app.db.models import Metadata


def apply_volume(metadata: Metadata, volume: VolumeMeasurement) -> None:
    metadata.volume_mm3 = volume_value(volume)
    metadata.volume_state = volume.state
    metadata.volume_method = (
        VolumeMethod.MESH_SURFACE_INTEGRAL
        if isinstance(volume, (VolumeMeasured, VolumeUnavailable))
        else None
    )
    metadata.volume_unavailable_cause = (
        volume.cause if isinstance(volume, VolumeUnavailable) else None
    )
    metadata.volume_not_calculated_cause = (
        volume.cause if isinstance(volume, VolumeNotCalculated) else None
    )


def read_volume(metadata: Metadata) -> VolumeMeasurement:
    if metadata.volume_state is VolumeState.MEASURED:
        if (
            metadata.volume_mm3 is None
            or metadata.volume_method is not VolumeMethod.MESH_SURFACE_INTEGRAL
            or metadata.volume_unavailable_cause is not None
            or metadata.volume_not_calculated_cause is not None
        ):
            raise ValueError("invalid persisted measured volume")
        return VolumeMeasured(metadata.volume_mm3)
    if metadata.volume_state is VolumeState.UNAVAILABLE:
        if (
            metadata.volume_mm3 is not None
            or metadata.volume_method is not VolumeMethod.MESH_SURFACE_INTEGRAL
            or metadata.volume_unavailable_cause is None
            or metadata.volume_not_calculated_cause is not None
        ):
            raise ValueError("invalid persisted unavailable volume")
        return VolumeUnavailable(metadata.volume_unavailable_cause)
    if metadata.volume_state is VolumeState.NOT_CALCULATED:
        if (
            metadata.volume_mm3 is not None
            or metadata.volume_method is not None
            or metadata.volume_unavailable_cause is not None
            or metadata.volume_not_calculated_cause is None
        ):
            raise ValueError("invalid persisted not calculated volume")
        return VolumeNotCalculated(metadata.volume_not_calculated_cause)
    if metadata.volume_state is VolumeState.LEGACY_UNASSESSED:
        if (
            metadata.volume_method is not None
            or metadata.volume_unavailable_cause is not None
            or metadata.volume_not_calculated_cause is not None
        ):
            raise ValueError("invalid persisted legacy volume")
        return VolumeLegacyUnassessed(metadata.volume_mm3)
    raise ValueError("invalid persisted volume state")
