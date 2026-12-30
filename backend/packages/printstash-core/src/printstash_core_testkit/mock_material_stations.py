"""Klipper objects of material stations, for the Moonraker emulator.

The shapes follow each vendor's field names. Every value is invented.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

QIDI_FILAMENTS_FILE = "officiall_filas_list.cfg"

_QIDI_FILAMENTS = """\
[fila3]
filament = PLA Sample
type = PLA

[fila8]
filament = PETG Sample
type = PETG

[colordict]
2 = #1F6FEB
5 = #E8590C

[vendor_list]
0 = Generic
1 = QIDI
"""


def _qidi_box(units: int, *, saves_names: bool) -> dict[str, dict[str, Any]]:
    """Per Box: a PLA spool, an empty slot, a PETG spool and a doubtful one."""
    box: dict[str, Any] = {}
    variables: dict[str, Any] = {"spool_slot0": 12}
    steppers: dict[str, dict[str, Any]] = {}
    for unit in range(units):
        box[f"box{unit}_is_online"] = 1
        for position, (inserted, runout) in enumerate(((1, 0), (0, 1), (1, 0), (1, 1))):
            index = unit * 4 + position
            box[f"box{unit}_box_inserted_{position}"] = inserted
            steppers[f"box_stepper slot{index}"] = {"runout_button": runout}
            first = position < 2
            if saves_names:
                variables[f"filament_slot{index}"] = "sample-material-id"
                variables[f"color_slot{index}"] = ["1F6FEB" if first else "E8590C"]
                prefix = f"box{unit}_filament_info_{position}_"
                box[f"{prefix}filament_type"] = "PLA" if first else "PETG-CF"
                box[f"{prefix}vendor_str"] = "QIDI"
                box[f"{prefix}filament_str"] = "Sample"
            else:
                variables[f"filament_slot{index}"] = 3 if first else 8
                variables[f"color_slot{index}"] = 2 if first else 5
                variables[f"vendor_slot{index}"] = 1
    controller: dict[str, Any] = {"box_count": units, "box": box}
    if saves_names:
        controller["extra"] = {
            "filament_info": {
                "filament_type": "TPU",
                "vendor_str": "Sample Maker",
                "filament_str": "Flex",
                "color_rgb_str": ["2B8A3E"],
            }
        }
    return {
        "multi_color_controller": controller,
        "save_variables": {"variables": variables},
        **steppers,
    }


def _qidi_box_extras() -> dict[str, dict[str, Any]]:
    """One Box: a spool, an empty slot with an old record, another and a silent one."""

    def record(material: str, brand: str, color: str) -> dict[str, Any]:
        return {
            "vendor_str": brand,
            "filament_str": "Sample",
            "filament_type": material,
            "color_rgb_str": [color],
            "min_temp": 200,
            "max_temp": 240,
        }

    return {
        "box_extras": {
            "loaded_slot": "slot2",
            "last_load_slot": "slot2",
            "boxes": [
                {
                    "aht20_humidity": 31,
                    "aht20_temp": 27,
                    "filament_info": [
                        record("PLA", "QIDI", "#1F6FEB"),
                        record("ABS", "QIDI", "#2B8A3E"),
                        record("PETG-CF", "Sample Maker", "#E8590C"),
                        {},
                    ],
                }
            ],
        },
        "save_variables": {
            "variables": {
                "filament_slot3": 8,
                "color_slot3": 5,
                "vendor_slot3": 1,
            }
        },
        "box_stepper slot0": {"runout_button": 0},
        "box_stepper slot1": {"runout_button": 1},
        "box_stepper slot2": {"runout_button": 0},
        "box_stepper slot3": {"runout_button": None},
    }


def _mmu(gates: int, *, spoolman: str) -> dict[str, dict[str, Any]]:
    """Gates that repeat: available, empty, buffered and unknown."""

    def per_gate(*values: Any) -> list[Any]:
        return [values[gate % len(values)] for gate in range(gates)]

    return {
        "mmu": {
            "enabled": True,
            "num_gates": gates,
            "gate_status": per_gate(1, 0, 2, -1),
            "gate_material": per_gate("PLA", "", "PETG", "ABS"),
            "gate_vendor": per_gate("Sample Maker", "", "", "Other Maker"),
            "gate_color": per_gate("1f6feb", "", "orange", "2b8a3eff"),
            "gate_color_rgb": per_gate(
                [0.122, 0.435, 0.922],
                [0.0, 0.0, 0.0],
                [1.0, 0.647, 0.0],
                [0.169, 0.541, 0.243],
            ),
            "gate_spool_id": per_gate(31, -1, 32, -1),
            "spoolman_support": spoolman,
        }
    }


def _snapmaker_u1() -> dict[str, dict[str, Any]]:
    """A sensed spool, an empty head, a tagged spool and an unnamed one."""

    def port(detected: bool) -> dict[str, Any]:
        return {"module_exist": True, "filament_detected": detected}

    return {
        "print_task_config": {
            "filament_exist": [True, False, True, True],
            "filament_type": ["PLA", "PLA", "PETG", "NONE"],
            "filament_sub_type": ["Matte", "NONE", "NONE", "NONE"],
            "filament_vendor": ["Snapmaker", "NONE", "Sample Maker", "NONE"],
            "filament_color_rgba": ["1F6FEBFF", "FFFFFFFF", "E8590CFF", "FFFFFFFF"],
            "filament_official": [True, False, True, False],
            "filament_spool_id": [21, 0, 0, 0],
        },
        "filament_feed left": {"extruder0": port(True), "extruder1": port(False)},
        "filament_feed right": {"extruder2": port(False), "extruder3": port(False)},
    }


def _lanes(*, changer: bool) -> dict[str, dict[str, Any]]:
    """What a lane changer, or a firmware without one, writes about its lanes."""
    lanes: dict[str, dict[str, Any]] = {}
    for number, (material, color, spool) in enumerate(
        (
            ("PLA", "#1F6FEB", 31),
            ("", "", None),
            ("PETG", "#E8590C", 32),
            ("ABS", "", None),
        )
    ):
        record: dict[str, Any] = {
            "lane": str(number),
            "material": material,
            "color": color,
        }
        if changer:
            record |= {
                "vendor_name": "Sample Maker" if material else "",
                "spool_id": spool,
                "weight": 640.5 if material else 0,
            }
        lanes[f"T{number}" if changer else f"lane{number}"] = record
    return lanes


class StationScene(StrEnum):
    QIDI_BOX = "qidi_box"
    QIDI_BOX_NAMES = "qidi_box_names"
    QIDI_BOX_EXTRAS = "qidi_box_extras"
    HAPPY_HARE = "happy_hare"
    HAPPY_HARE_LARGE = "happy_hare_large"
    ACE = "ace"
    SNAPMAKER_U1 = "snapmaker_u1"
    LANE_CHANGER = "lane_changer"
    WRITTEN_LANES = "written_lanes"

    def objects(self) -> dict[str, dict[str, Any]]:
        match self:
            case StationScene.QIDI_BOX:
                return _qidi_box(1, saves_names=False)
            case StationScene.QIDI_BOX_NAMES:
                return _qidi_box(4, saves_names=True)
            case StationScene.QIDI_BOX_EXTRAS:
                return _qidi_box_extras()
            case StationScene.HAPPY_HARE:
                return _mmu(8, spoolman="readonly")
            case StationScene.HAPPY_HARE_LARGE:
                return _mmu(64, spoolman="readonly")
            case StationScene.ACE:
                return _mmu(4, spoolman="off")
            case StationScene.SNAPMAKER_U1:
                return _snapmaker_u1()
            case StationScene.LANE_CHANGER:
                return {
                    "AFC": {"current_lane": None},
                    **{
                        f"AFC_lane leg{number}": {
                            "map": key,
                            "material": record["material"],
                            "color": record["color"],
                            "spool_id": record["spool_id"],
                        }
                        for number, (key, record) in enumerate(
                            _lanes(changer=True).items()
                        )
                    },
                }
            case StationScene.WRITTEN_LANES:
                return {}

    def lane_data(self) -> dict[str, dict[str, Any]] | None:
        """The ``lane_data`` namespace, or None when nobody writes it."""
        match self:
            case StationScene.LANE_CHANGER:
                return _lanes(changer=True)
            case StationScene.WRITTEN_LANES:
                return _lanes(changer=False)
            case _:
                return None

    def config_files(self) -> dict[str, bytes]:
        if self in (StationScene.QIDI_BOX, StationScene.QIDI_BOX_EXTRAS):
            return {QIDI_FILAMENTS_FILE: _QIDI_FILAMENTS.encode()}
        return {}
