"""A queued plate gets an answer about its feeds before anything is uploaded.

A printer whose only AMS takes no assignment must not ask for one: the person
could never give it, and the job would wait for ever.
"""

import pytest

from app.core.errors import OperationError
from app.db.models import (
    FeedHoldReason,
    FileType,
    MaterialSource,
    PrinterProvider,
)
from app.modules.printing import feed_assignments
from app.schemas.feed_assignments import FeedSelection
from tests.factories import (
    build_file,
    build_material_slot,
    build_model,
    build_printer,
)
from tests.factories.stock_reservations import build_sliced_demand


@pytest.fixture
def validate(db_session):
    """Ask whether a plate with these weights may use these feeds."""

    def ask(trays: list[str], filaments: int, chosen: list[str]) -> None:
        printer = build_printer(
            db_session,
            provider=PrinterProvider.BAMBU_LAN,
            bambu_serial="01P00A000000001",
            provider_material_sync_enabled=True,
        )
        for tray in trays:
            build_material_slot(
                db_session,
                printer,
                slot_key=tray,
                color_hex="#445566",
                source=MaterialSource.BAMBU_AMS,
            )
        file = build_file(
            db_session,
            build_model(db_session),
            file_type=FileType.GCODE,
            filename="plates.gcode.3mf",
        )
        plate = build_sliced_demand(
            db_session, file, 1, dict.fromkeys(range(filaments), 5.0)
        )
        plate.project_filament_count = filaments
        db_session.add(plate)
        db_session.commit()
        feed_assignments.validate(
            db_session,
            printer,
            file.id,
            1,
            [
                FeedSelection(
                    filament_index=index,
                    slot_key=key,
                    expected_material="PLA",
                    expected_color="#445566",
                )
                for index, key in enumerate(chosen)
            ],
        )

    return ask


class TestValidate:
    @pytest.mark.parametrize(
        ("trays", "filaments", "chosen"),
        [
            pytest.param(
                ["ams:0:0", "ams:0:1", "ams:128:0"],
                2,
                ["ams:0:0", "ams:0:1"],
                id="normal-trays-beside-an-ams-ht",
            ),
            pytest.param(["ams:128:0"], 1, [], id="one-filament-with-only-an-ams-ht"),
        ],
    )
    def test_accepts_a_plate_the_printer_can_feed(
        self, validate, trays, filaments, chosen
    ):
        assert validate(trays, filaments, chosen) is None

    @pytest.mark.parametrize(
        ("trays", "chosen"),
        [
            pytest.param(
                ["ams:0:0", "ams:128:0"], ["ams:0:0", "ams:128:0"], id="ams-ht-tray"
            ),
            pytest.param(["ams:128:0"], [], id="only-an-ams-ht"),
            pytest.param(
                ["ams:128:0", "external"],
                ["external", "external"],
                id="only-an-ams-ht-from-the-external-spool",
            ),
        ],
    )
    def test_refuses_several_filaments_it_cannot_assign(self, validate, trays, chosen):
        with pytest.raises(OperationError) as refused:
            validate(trays, 2, chosen)

        assert refused.value.code == FeedHoldReason.UNSUPPORTED
