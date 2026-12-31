"""Close restored access in the staged snapshot, before anything can read it.

The swap publishes the snapshot whole, on SQLite and PostgreSQL alike. The live
database is still in place here, and the restore fence keeps it from changing, so
it can say which credentials were still good. A restore that stops before the
swap discards the snapshot and has changed nobody's access.
"""

from dataclasses import asdict
from pathlib import Path

from sqlalchemy.engine import URL
from sqlmodel import Session, create_engine

from app.db.models import User
from app.db.session import get_session_factory
from app.modules.administration import audit
from app.modules.identity import restored_access


def close_restored_access(database_path: Path) -> None:
    with get_session_factory().scoped_session() as session:
        replaced = restored_access.read_live(session)
    actor_id, ip = audit.current_audit_context()
    engine = create_engine(
        URL.create("sqlite", database=str(database_path)), hide_parameters=True
    )
    try:
        with Session(engine) as session:
            closed = restored_access.close(session, replaced)
            audit.record(
                session,
                action="restore.access_closed",
                resource_type="backup",
                actor_id=known_actor(session, actor_id),
                ip=ip,
                diff=asdict(closed),
            )
    finally:
        engine.dispose()


def known_actor(session: Session, actor_id: int | None) -> int | None:
    """The actor behind a restore, if the restored database has that account."""
    if actor_id is None or session.get(User, actor_id) is None:
        return None
    return actor_id
