"""One artifact against several printers, for the operator's "where can I print this?"

`compatibility_for_printer` answers about one machine; this is what the UI calls
when someone is choosing. Two things make it more than a loop.

It lists the artifact's requirements per extruder, because a multi-tool job's
verdict is unreadable without them — "unknown" on a two-material print means
something different depending on which tool could not be matched, and the
operator fixing it needs to know which spool to change.

And it carries a verdict per printer rather than a single best answer, so the
list can be shown ranked and greyed rather than filtered down to one machine the
operator did not choose.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session

from app.core.errors import OperationError
from app.db.models import CompatibilityPolicy, DerivativeKind, FileType, Printer, User
from app.modules.printing import materials
from tests._statements import StatementLog
from tests.factories import (
    build_derivative,
    build_file,
    build_material_requirement,
    build_model,
    build_printer_tool,
)
from tests.factories.printable import build_free_printer, build_printable
from tests.factories.stock_reservations import build_sliced_demand
from tests.integration.modules.printing.materials.conftest import requiring


class TestCompatibilityReport:
    def test_lists_the_artifacts_requirement_for_every_extruder(
        self, db_session: Session, printer: Printer
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)
        build_material_requirement(
            db_session, artifact, tool_index=1, material_type="PETG"
        )

        report = materials.compatibility_report(
            db_session, int(artifact.id), [int(printer.id)]
        )

        # Without the per-tool breakdown an "unknown" verdict on a two-material
        # print does not tell the operator which spool to change.
        assert [row.tool_index for row in report.requirements] == [0, 1]

    def test_reports_a_verdict_for_each_printer_it_was_asked_about(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)

        report = materials.compatibility_report(
            db_session, int(artifact.id), [int(printer.id)]
        )

        # A printer with nothing declared is unproven, not excluded: the operator
        # sees it greyed with a reason rather than missing from the list.
        assert [row.verdict for row in report.printers] == ["unknown"]

    def test_scopes_confirmation_to_the_selected_plate(
        self, db_session: Session, printer: Printer
    ) -> None:
        artifact = build_file(
            db_session,
            build_model(db_session),
            file_type=FileType.GCODE,
            filename="Plates.gcode.3mf",
        )
        build_printer_tool(db_session, printer, nozzle_diameter_mm=0.6)
        for plate in (1, 2):
            build_sliced_demand(db_session, artifact, plate, {0: 60})
        build_derivative(
            db_session,
            artifact,
            DerivativeKind.METADATA,
            output_json=json.dumps(
                {
                    "plate_metadata": [
                        {"number": plate, "metadata": {"nozzle_diameter_mm": 0.4}}
                        for plate in (1, 2)
                    ]
                }
            ),
        )
        assert artifact.id is not None and printer.id is not None
        report = materials.compatibility_report(
            db_session, artifact.id, [printer.id], plate_index=1
        )
        evidence = report.printers[0].compatibility_confirmation
        assert evidence is not None

        with pytest.raises(OperationError, match=materials.CONFIRMATION_REQUIRED):
            materials.require_compatibility_confirmation(
                db_session,
                artifact.id,
                printer.id,
                2,
                CompatibilityPolicy.ALLOW_MISMATCH,
                evidence,
            )

    def test_names_the_machine_the_file_was_sliced_for(
        self, db_session: Session
    ) -> None:
        """The confirmation has to say which machine, not a slicer's part code."""
        a1 = build_free_printer(db_session, "A1", machine="Bambu Lab A1")
        x1 = build_free_printer(db_session, "X1", machine="Bambu Lab X1 Carbon")
        file = build_printable(db_session, build_model(db_session), machine="BL-P001")

        report = materials.compatibility_report(
            db_session, int(file.id), [int(a1.id), int(x1.id)]
        )

        assert report.sliced_for == "Bambu Lab X1 Carbon"
        assert [row.verdict for row in report.printers] == ["mismatch", "compatible"]

    def test_more_printers_read_the_fleet_once(self, db_session: Session) -> None:
        file = build_printable(db_session, build_model(db_session), machine="Voron 2.4")
        printers = [build_free_printer(db_session, f"P{n}") for n in range(8)]
        reads = []
        for count in (1, 8):
            db_session.expire_all()
            with StatementLog().recording() as log:
                materials.compatibility_report(
                    db_session, int(file.id), [int(row.id) for row in printers[:count]]
                )
            reads.append(
                sum(
                    "LEFT OUTER JOIN printer_profile" in " ".join(row.sql.split())
                    for row in log.statements
                )
            )

        assert reads == [1, 1]
