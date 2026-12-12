"""A first observation racing the metadata commit must see the same slicer facts."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import DerivativeKind, PrintJob, PrintJobState, User
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.production_attempts import MaterialExtractionState, ProductionAttempt
from app.modules.derivatives import records
from app.modules.derivatives.kinds import recipes_for
from app.modules.library import revisions
from app.modules.printing import production_attempts
from app.modules.printing.expenses import jobs, late_material
from tests.factories.energy_meters import RATES
from tests.factories.identity import build_user
from tests.factories.library import build_file, build_model
from tests.factories.printers import build_print_job
from tests.factories.printing_races import race_engine as race_engine


def _race_capture(
    race_engine: Engine, job_id: int, change: Callable[[Session], None]
) -> None:
    start = Barrier(2, timeout=15)

    def observe(session: Session) -> None:
        run = session.get(PrintJob, job_id)
        assert run is not None
        production_attempts.record(session, run)
        session.commit()

    def run_transaction(action: Callable[[Session], None]) -> None:
        with Session(race_engine) as session:
            start.wait()
            action(session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        operations = [
            pool.submit(run_transaction, action) for action in (observe, change)
        ]
        for operation in operations:
            operation.result(timeout=30)


class TestPublicationRace:
    def test_concurrent_capture_retains_one_estimate(self, race_engine: Engine) -> None:
        with Session(race_engine) as session:
            # The payload is visible to the reader only after mark_ready commits.
            meta = {"filament_weight_g": 50}
            artifact = build_file(
                session, build_model(session), filename="coupon.gcode", metadata=meta
            )
            job = build_print_job(
                session,
                artifact,
                state=PrintJobState.COMPLETED,
                source="manual",
                production_rates=RATES,
            )
            job_id = job.id
            kind = DerivativeKind.METADATA
            claim = records.begin(
                session, artifact, kind, recipes_for(artifact)[kind], now=utcnow()
            )
            token = records.attempt(session, artifact, claim)
            session.commit()

        def publish(session: Session) -> None:
            file = records.mark_ready(session, token, now=utcnow())
            late_material.publish(
                session,
                file,
                meta,
                [],
                {},
                request=jobs.request,
            )
            session.commit()

        assert job_id is not None
        _race_capture(race_engine, job_id, publish)
        with Session(race_engine) as session:
            attempt = session.exec(select(ProductionAttempt)).one()
            assert attempt.material_extraction_state == MaterialExtractionState.READY
            assert attempt.production_rates == {**RATES, "slicer_grams": 50}
            assert attempt.filament_used_g is None
            work = session.exec(select(AttemptSettlement)).one()
            assert work.attempt_id == attempt.id
            assert work.due_at is not None

    def test_concurrent_trash_leaves_no_pending_capture(
        self, race_engine: Engine
    ) -> None:
        with Session(race_engine) as session:
            actor_id = build_user(session, superuser=True).id
            artifact = build_file(
                session, build_model(session), filename="pending.gcode"
            )
            job = build_print_job(
                session, artifact, state=PrintJobState.COMPLETED, source="manual"
            )
            pending = production_attempts.record(session, job)
            assert (
                pending is not None
                and pending.material_extraction_state == MaterialExtractionState.PENDING
            )
            another = build_print_job(
                session, artifact, state=PrintJobState.COMPLETED, source="manual"
            )
            model_id, file_id, job_id = artifact.model_id, artifact.id, another.id
            session.commit()

        def remove(session: Session) -> None:
            assert actor_id is not None and file_id is not None
            actor = session.get(User, actor_id)
            assert actor is not None
            revisions.remove_revision(session, actor, model_id, file_id)

        assert job_id is not None
        _race_capture(race_engine, job_id, remove)
        with Session(race_engine) as session:
            attempts = session.exec(select(ProductionAttempt)).all()
            assert len(attempts) == 2
            for row in attempts:
                assert row.material_extraction_state == MaterialExtractionState.REVIEW
                assert row.gcode_material_evidence == {
                    "review_reason": "revision_unavailable"
                }
            assert len(session.exec(select(AttemptSettlement)).all()) == 2
