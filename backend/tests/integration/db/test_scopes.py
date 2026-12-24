"""An absorbed print remains available for repair, outside live and trash views."""

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import PrintJob
from app.db.scopes import live, trashed
from tests.factories import a_gcode_artifact, build_print_job


class TestPrintJobScopes:
    def test_keeps_absorbed_jobs_out_of_both_scopes(self, db_session: Session) -> None:
        file = a_gcode_artifact(db_session, "Cube")
        survivor = build_print_job(db_session, file)
        absorbed = build_print_job(
            db_session,
            file,
            dedupe_absorbed_at=utcnow(),
            dedupe_survivor_id=survivor.id,
        )
        deleted = build_print_job(db_session, file, deleted_at=utcnow())

        ids = select(PrintJob.id).order_by(col(PrintJob.id))
        assert db_session.exec(ids).all() == [survivor.id, absorbed.id, deleted.id]
        assert db_session.exec(ids.where(live(PrintJob))).all() == [survivor.id]
        assert db_session.exec(ids.where(trashed(PrintJob))).all() == [deleted.id]
