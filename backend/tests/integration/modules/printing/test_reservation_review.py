"""Reservation preview resolves one plate and one fresh stock observation.

These rows pin the refusals before any forecast: a missing artifact, a plate
the artifact cannot carry or must name, and an observation that has expired.
"""

from datetime import timedelta

import pytest
from sqlmodel import Session

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import FileType
from app.modules.printing import reservation_review
from app.modules.printing.spool_reservations.types import StockActor, StockObservation
from app.schemas.spool_reservations import (
    ObservationState,
    ReservationPreviewRequest,
)
from tests.factories.stock_reservations import build_sliced_demand


def _code(error: pytest.ExceptionInfo[OperationError]) -> str:
    return error.value.code


class TestPrintFile:
    def test_reports_a_missing_artifact(self, db_session: Session, make_user) -> None:
        admin = make_user("review-admin", superuser=True)

        with pytest.raises(OperationError) as error:
            reservation_review._file_for_print(
                db_session, admin, 999_999, reservation_review.CollectionRole.EDIT
            )

        assert _code(error) == "file_not_found"


class TestPreviewCandidate:
    def test_refuses_an_artifact_that_is_not_gcode(
        self, db_session: Session, make_user, make_model, make_file
    ) -> None:
        admin = make_user("review-admin", superuser=True)
        file = make_file(make_model(), file_type=FileType.THREE_MF)
        draft = ReservationPreviewRequest(file_id=file.id, printer_id=1, mode="queue")

        with pytest.raises(OperationError) as error:
            reservation_review._preview_candidate(
                db_session, StockActor(admin.id, admin.auth_version), draft
            )

        assert _code(error) == "file_not_gcode"


class TestDraftPlate:
    def test_plain_gcode_refuses_a_plate(
        self, db_session: Session, make_model, make_file
    ) -> None:
        file = make_file(make_model(), file_type=FileType.GCODE)

        with pytest.raises(OperationError) as error:
            reservation_review._draft_plate(db_session, file, 1)

        assert _code(error) == "plate_not_supported"

    def test_project_with_several_plates_needs_a_choice(
        self, db_session: Session, make_model, make_file
    ) -> None:
        file = make_file(make_model(), file_type=FileType.THREE_MF)
        build_sliced_demand(db_session, file, 1, {0: 5})
        build_sliced_demand(db_session, file, 2, {0: 5})

        with pytest.raises(OperationError) as error:
            reservation_review._draft_plate(db_session, file, None)

        assert _code(error) == "plate_selection_required"

    def test_project_with_one_plate_selects_it(
        self, db_session: Session, make_model, make_file
    ) -> None:
        file = make_file(make_model(), file_type=FileType.THREE_MF)
        build_sliced_demand(db_session, file, 3, {0: 5})

        assert reservation_review._draft_plate(db_session, file, None) == 3

    def test_refuses_a_plate_the_project_lacks(
        self, db_session: Session, make_model, make_file
    ) -> None:
        file = make_file(make_model(), file_type=FileType.THREE_MF)
        build_sliced_demand(db_session, file, 1, {0: 5})

        with pytest.raises(OperationError) as error:
            reservation_review._draft_plate(db_session, file, 4)

        assert _code(error) == "embedded_gcode_not_found"


class TestObservation:
    def test_expired_observation_is_unavailable(self) -> None:
        observed = utcnow() - timedelta(minutes=10)
        observation = StockObservation(
            "spoolman",
            StockActor(1, 1),
            1,
            1,
            observed,
            observed + timedelta(minutes=1),
            {},
        )

        read = reservation_review._observed(observation, ObservationState.FRESH)

        assert read.state == ObservationState.UNAVAILABLE
