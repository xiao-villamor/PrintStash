"""Hold the restored print queue in the staged snapshot, before anything can read it."""

from pathlib import Path

from sqlalchemy.engine import URL
from sqlmodel import Session, create_engine

from app.modules.printing import restored_jobs


def hold_restored_queue(database_path: Path) -> None:
    # The swap publishes this snapshot whole, on SQLite and PostgreSQL alike.
    # Holding afterwards would leave a dispatcher time to claim a job.
    engine = create_engine(URL.create("sqlite", database=str(database_path)))
    try:
        with Session(engine) as session:
            restored_jobs.hold_all(session)
            session.commit()
    finally:
        engine.dispose()
