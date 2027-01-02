"""One physical execution settles a local commitment at most once.

Slicer demand reserves capacity. Without an unambiguous printer measurement,
the stock must stay open for operator review.
"""

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    LocalSpoolMovement,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
)
from app.modules.printing import (
    print_results,
    print_spools,
    production_attempts,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.spool_inventory import ledger, source
from tests.factories import build_file, build_model, build_print_job, build_printer
from tests.factories.protocols import MakeLocalSpool


class TestLocalStockExecution:
    @pytest.mark.parametrize(
        ("grams", "final_mm", "expected", "state"),
        [
            (3.4567, 1200, 96543, PrintJobState.COMPLETED),
            (3.4567, 1200, 96543, PrintJobState.CANCELLED),
            (3.4567, 1200, 96543, PrintJobState.FAILED),
            (3.4567, None, 100000, PrintJobState.CANCELLED),
            (3.4567, 10, 100000, PrintJobState.FAILED),
            (None, 1200, 100000, PrintJobState.COMPLETED),
            (0, 1200, 100000, PrintJobState.COMPLETED),
            (101, 1200, 100000, PrintJobState.COMPLETED),
            (3.4567, None, 100000, PrintJobState.COMPLETED),
            (3.4567, 10, 100000, PrintJobState.COMPLETED),
        ],
    )
    def test_terminal_replay_preserves_measured_balance(
        self,
        db_session: Session,
        make_local_spool: MakeLocalSpool,
        grams,
        final_mm,
        expected,
        state,
    ):
        roll = make_local_spool(
            "Copper",
            remaining_g=100,
            specifications={"diameter_mm": 2, "density_g_cm3": 1.25, "price": 20},
        )
        target = source.stock_target(*spoolman_editing.read(db_session))
        assert target is not None
        file = build_file(db_session, build_model(db_session))
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            file,
            printer=printer,
            state=state,
            started_at=utcnow(),
            finished_at=utcnow(),
            filament_used_g=grams,
            filament_used_mm=1200,
        )
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(roll.id, roll.name, None),
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        basis = print_results.filament_mass_basis(db_session, job)
        assert basis is not None and basis.grams(1000) == 3.93
        if grams:
            assert print_results.resolve_completion_cost(db_session, job)[1] == round(
                grams * 0.02, 4
            )
        attempt = SpoolReservationAttempt(
            job_id=job.id,
            printer_id=printer.id,
            plate_index=None,
            dispatch_number=job.dispatch_attempts,
            selection_target=target,
            demands_g={str(roll.id): "60"},
            state=StockAttemptState.COMMAND_PENDING,
        )
        db_session.add(attempt)
        db_session.commit()
        production_attempts.record(
            db_session,
            job,
            observed=True,
            end_observed=True,
            terminal_usage=True,
            terminal_filament_mm=final_mm,
        )
        db_session.commit()
        spool_reservations.stage_terminal(db_session, job)
        db_session.commit()
        db_session.refresh(roll)
        assert roll.remaining_mg == expected
        charged = expected < 100000
        assert attempt.state == (
            StockAttemptState.SETTLED if charged else StockAttemptState.TERMINAL
        )
        assert len(db_session.exec(select(LocalSpoolMovement)).all()) == (
            2 if charged else 1
        )

    @pytest.mark.parametrize(
        ("state", "multi", "expected"),
        [
            (PrintJobState.PRINTING, False, 2.75),
            (PrintJobState.PAUSED, False, 2.75),
            (PrintJobState.PRINTING, True, None),
            (PrintJobState.COMPLETED, False, None),
        ],
    )
    def test_active_usage_requires_an_unambiguous_current_dispatch(
        self,
        db_session: Session,
        make_local_spool: MakeLocalSpool,
        state,
        multi,
        expected,
    ):
        roll = make_local_spool("Copper", remaining_g=100)
        target = source.stock_target(*spoolman_editing.read(db_session))
        assert target is not None
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=printer,
            state=state,
            filament_used_g=2.75,
            filament_used_mm=900,
        )
        print_spools.stage_plan(
            db_session,
            job,
            print_spools.plan_from_legacy(roll.id, roll.name, None),
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        demands = {str(roll.id): "60"}
        if multi:
            demands["98765"] = "20"
        attempt = SpoolReservationAttempt(
            job_id=job.id,
            printer_id=printer.id,
            plate_index=job.plate_index,
            dispatch_number=job.dispatch_attempts,
            selection_target=target,
            demands_g=demands,
            state=StockAttemptState.COMMAND_PENDING,
        )
        db_session.add(attempt)
        db_session.commit()
        assert ledger.active_usage(db_session).get(roll.id) == expected
        job.dispatch_attempts += 1
        db_session.add(job)
        db_session.commit()
        assert ledger.active_usage(db_session) == {}
        assert roll.remaining_mg == 100000
