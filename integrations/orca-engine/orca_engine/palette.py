"""Pinned material slots for a single approved machine and process."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from .errors import Code, Refusal
from .profiles import Profile, bed_temperature_keys, supports_multicolor

PURGE_MM3 = 400


@dataclass(frozen=True)
class Slot:
    profile_id: str
    profile: Profile
    color: str

    def snapshot(self) -> dict:
        return {
            "profile_id": self.profile_id,
            "profile_sha256": self.profile.sha256,
            "color": self.color,
            "filament": self.profile.filament,
            "parents": self.profile.parents["filament"],
        }


Palette = tuple[Slot, ...]


def _compatible(primary: Profile, other: Profile) -> bool:
    return (
        primary.machine == other.machine
        and primary.process == other.process
        and all(
            primary.filament.get(k) == other.filament.get(k)
            for k in (
                "filament_type",
                "filament_diameter",
                "nozzle_temperature",
                "nozzle_temperature_initial_layer",
                *bed_temperature_keys(primary.process),
                "filament_start_gcode",
                "filament_end_gcode",
                "filament_retraction_length",
                "filament_retract_length_toolchange",
                "filament_retract_restart_extra_toolchange",
            )
        )
    )


def resolve_palette(
    raw: object,
    primary_id: str,
    primary: Profile,
    load: Callable[[str], Profile],
) -> Palette:
    if not isinstance(raw, list) or len(raw) > 4:
        raise Refusal(Code.INCOMPATIBLE, "Choose up to four approved filament profiles")
    approved = {primary_id: primary}
    result = []
    for row in raw:
        if (
            not isinstance(row, dict)
            or set(row) != {"profile_id", "profile_sha256", "color"}
            or not isinstance(row["profile_id"], str)
            or not isinstance(row["color"], str)
            or not re.fullmatch(r"#[0-9A-F]{6}", row["color"])
        ):
            raise Refusal(
                Code.INCOMPATIBLE,
                "Expected an approved profile and a six-digit RGB color",
            )
        key = row["profile_id"]
        if not result and key != primary_id:
            raise Refusal(
                Code.INCOMPATIBLE, "The first filament must match the selected profile"
            )
        if key not in approved:
            approved[key] = load(key)
        profile = approved[key]
        if row["profile_sha256"] != profile.sha256 or not _compatible(primary, profile):
            raise Refusal(
                Code.INCOMPATIBLE,
                "Select matching machine, process, material and temperature profiles",
            )
        result.append(Slot(key, profile, row["color"]))
    if len(result) > 1 and not all(
        supports_multicolor(slot.profile) for slot in result
    ):
        raise Refusal(
            Code.INCOMPATIBLE,
            "Choose a machine with a verified filament change sequence",
        )
    return tuple(result)


def flush_settings(count: int) -> dict:
    return {
        "flush_volumes_matrix": [
            str(0 if i == j else PURGE_MM3) for i in range(count) for j in range(count)
        ],
        "flush_volumes_vector": ["140", "140"] * count,
        "flush_multiplier": ["1"],
    }
