"""Interpret volume evidence before ingesting a file."""

from collections.abc import Mapping

from printstash_core.mesh.measurements import (
    VolumeLegacyUnassessed,
    VolumeMeasurement,
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
    decode_volume,
    validate_geometry_extents,
    volume_value,
)

from app.db.models import FileType


def incoming_volume(
    meta: Mapping[str, object] | None, file_type: FileType
) -> VolumeMeasurement:
    """Validate caller facts before allocating a version or publishing bytes."""
    payload = {} if meta is None else meta
    validate_geometry_extents(payload)
    internal_columns = {
        "volume_state",
        "volume_method",
        "volume_unavailable_cause",
        "volume_not_calculated_cause",
    }
    if internal_columns.intersection(payload):
        raise ValueError(
            "volume evidence uses volume_measurement, not internal columns"
        )
    if "volume_measurement" in payload:
        volume = decode_volume(payload["volume_measurement"])
        if "volume_mm3" in payload:
            scalar = VolumeLegacyUnassessed.from_value(payload["volume_mm3"])
            if scalar.value_mm3 != volume_value(volume):
                raise ValueError("volume scalar disagrees with evidence")
        return volume
    if "volume_mm3" in payload:
        # Legacy describes the old scalar-only shape, not this Artifact's age.
        return VolumeLegacyUnassessed.from_value(payload["volume_mm3"])
    return VolumeNotCalculated(
        VolumeNotCalculatedCause.NOT_APPLICABLE
        if file_type in (FileType.GCODE, FileType.DXF)
        else VolumeNotCalculatedCause.ENRICHMENT_PENDING
    )
