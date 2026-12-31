"""Material corrections update both the old and new print combinations."""

from app.db.models import Metadata, PrintJobState
from app.modules.analytics.duckdb_projection import connect, project_print_jobs
from app.modules.analytics.outcomes import (
    CombinationOutcomes,
    PrintCombination,
    duck_combination_outcomes,
)


class TestCombinationOutcomes:
    def test_reassigns_outcomes_when_the_slicer_material_changes(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        model = make_model()
        file = make_file(model)
        printer = make_printer()
        metadata = Metadata(file_id=file.id, material_type="PLA")
        db_session.add(metadata)
        make_print_job(file, printer=printer, state=PrintJobState.FAILED)
        path = tmp_path / "prints.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        old = PrintCombination(model.id, printer.id, "PLA")
        new = PrintCombination(model.id, printer.id, "PETG")
        with connect(path) as stored:
            assert duck_combination_outcomes(stored, old) == CombinationOutcomes(
                0, 1, 0
            )
        metadata.material_type = "PETG"
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        with connect(path) as stored:
            assert duck_combination_outcomes(stored, old) == CombinationOutcomes(
                0, 0, 0
            )
            assert duck_combination_outcomes(stored, new) == CombinationOutcomes(
                0, 1, 0
            )
