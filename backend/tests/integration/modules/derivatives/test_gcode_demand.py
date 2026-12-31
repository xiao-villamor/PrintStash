"""Plain G-code demand is read only from current, well-formed source evidence."""

import json
from decimal import Decimal

from printstash_core.gcode.print_demand import PrintDemand

from app.db.models import DerivativeKind, File, FileType
from app.modules.derivatives.gcode_demand import publication, published_demand
from tests.factories.ops import build_derivative


def _plain_gcode(make_file, make_model) -> File:
    return make_file(make_model(), filename="part.gcode", file_type=FileType.GCODE)


def _publish(db_session, file: File, evidence: dict[str, str | int]) -> None:
    build_derivative(
        db_session,
        file,
        DerivativeKind.METADATA,
        output_json=json.dumps({"plain_gcode_demand": evidence}),
    )


class TestPublication:
    """Evidence names the source revision, weight and extruder."""

    def test_publication_names_the_extruder(self, make_file, make_model):
        file = _plain_gcode(make_file, make_model)

        assert publication(file, PrintDemand(Decimal("12.5"), 2)) == {
            "plain_gcode_demand": {
                "source_sha256": file.sha256,
                "grams": "12.5",
                "tool_index": 2,
            }
        }


class TestPublishedDemand:
    """Only current, well-formed evidence becomes demand."""

    def test_reads_nothing_without_files(self, db_session):
        assert published_demand(db_session, {}) == {}

    def test_reads_demand_with_its_extruder(self, db_session, make_file, make_model):
        file = _plain_gcode(make_file, make_model)
        _publish(
            db_session,
            file,
            publication(file, PrintDemand(Decimal("12.5"), 1))["plain_gcode_demand"],
        )
        assert file.id is not None

        assert published_demand(db_session, {file.id: file.sha256}) == {
            file.id: PrintDemand(Decimal("12.5"), 1)
        }

    def test_ignores_evidence_for_another_revision(
        self, db_session, make_file, make_model
    ):
        file = _plain_gcode(make_file, make_model)
        _publish(db_session, file, {"source_sha256": file.sha256, "grams": "4"})
        assert file.id is not None

        assert published_demand(db_session, {file.id: "0" * 64}) == {}

    def test_ignores_unusable_grams(self, db_session, make_file, make_model):
        file = _plain_gcode(make_file, make_model)
        _publish(db_session, file, {"source_sha256": file.sha256, "grams": "0"})
        assert file.id is not None

        assert published_demand(db_session, {file.id: file.sha256}) == {}

    def test_ignores_numeric_grams(self, db_session, make_file, make_model):
        file = _plain_gcode(make_file, make_model)
        _publish(db_session, file, {"source_sha256": file.sha256, "grams": 4})
        assert file.id is not None

        assert published_demand(db_session, {file.id: file.sha256}) == {}

    def test_ignores_an_unreadable_extruder(self, db_session, make_file, make_model):
        file = _plain_gcode(make_file, make_model)
        _publish(
            db_session,
            file,
            {"source_sha256": file.sha256, "grams": "4", "tool_index": "1234"},
        )
        assert file.id is not None

        assert published_demand(db_session, {file.id: file.sha256}) == {}
