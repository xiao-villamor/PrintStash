"""Normalize a supported QIDI Box configuration without sending printer commands."""

import re
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class QidiBoxFeed:
    index: int
    occupied: bool | None
    spool_id: int | None
    tool_indexes: tuple[int, ...]


def qidi_box_feeds(
    status: Mapping[str, object], settings: Mapping[str, object]
) -> tuple[QidiBoxFeed, ...] | None:
    controller = status.get("multi_color_controller")
    if not isinstance(controller, Mapping):
        return None
    box = controller.get("box")
    if not isinstance(box, Mapping) or controller.get("box_count") != 1:
        return None
    operation = controller.get("operation")
    saved = status.get("save_variables")
    variables = saved.get("variables") if isinstance(saved, Mapping) else None
    stable = (
        box.get("box0_is_online") == 1
        and box.get("is_tool_change") == 0
        and isinstance(operation, Mapping)
        and operation.get("operate_state") == 0
    )
    accepts_fixed_mapping = stable and controller.get("auto_reload_detect") == 0
    feeds = []
    for index in range(4):
        inserted = box.get(f"box0_box_inserted_{index}")
        occupied = bool(inserted) if stable and inserted in (0, 1) else None
        spool_id = (
            variables.get(f"spool_slot{index}")
            if occupied and isinstance(variables, Mapping)
            else None
        )
        entry = settings.get(f"gcode_macro t{index}")
        gcode = entry.get("gcode") if isinstance(entry, Mapping) else None
        fixed = (
            accepts_fixed_mapping
            and isinstance(gcode, str)
            and re.search(rf"^\s*T_MANAGER\s+T={index}\s*$", gcode, re.MULTILINE)
            and re.search(
                rf"\bprinter\.save_variables\.variables\.spool_slot{index}\b", gcode
            )
        )
        feeds.append(
            QidiBoxFeed(
                index=index,
                occupied=occupied,
                spool_id=spool_id if type(spool_id) is int and spool_id > 0 else None,
                tool_indexes=(index,) if fixed else (),
            )
        )
    return tuple(feeds)
