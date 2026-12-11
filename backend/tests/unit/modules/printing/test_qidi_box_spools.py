"""QIDI observations use current occupancy and the installed tool macro."""

from app.modules.printing.qidi_box_spools import qidi_box_feeds


def test_reports_all_slots_with_the_verified_tool_mapping() -> None:
    status = {
        "multi_color_controller": {
            "box_count": 1,
            "auto_reload_detect": 0,
            "operation": {"operate_state": 0},
            "box": {
                "box0_is_online": 1,
                "is_tool_change": 0,
                "box0_box_inserted_0": 0,
                "box0_box_inserted_1": 1,
                "box0_box_inserted_2": 1,
                "box0_box_inserted_3": 1,
            },
        },
        "save_variables": {"variables": {"spool_slot0": 50, "spool_slot1": 7}},
    }
    settings = {
        "gcode_macro t1": {
            "gcode": "T_MANAGER T=1\n{% set sid = printer.save_variables.variables.spool_slot1 %}"
        }
    }

    slots = qidi_box_feeds(status, settings)
    assert slots is not None
    assert [(slot.occupied, slot.spool_id, slot.tool_indexes) for slot in slots] == [
        (False, None, ()),
        (True, 7, (1,)),
        (True, None, ()),
        (True, None, ()),
    ]


def test_unrecognized_controller_does_not_claim_slots() -> None:
    assert qidi_box_feeds({"multi_color_controller": {"box_count": 2}}, {}) is None
