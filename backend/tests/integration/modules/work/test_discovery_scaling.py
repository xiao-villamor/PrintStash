"""Polling the work catalog stays bounded with a mixed library and growing completed-job history."""

from sqlmodel import Session

from app.bootstrap.work import definitions
from app.core.time import utcnow
from app.db.models import FileType, JobKind, JobState


def test_discovery_statement_counts_are_independent_of_history(
    db_session, make_model, make_file, make_job, sql_statements
):
    now = utcnow()
    sources = {d.name: d.source for d in definitions() if d.source is not None}
    counts = {}
    for i in range(16):
        model = make_model(f"Fixture {i}")
        file_type = FileType.GCODE if i % 4 == 0 else FileType.STL
        make_file(model, file_type=file_type, trashed=i % 8 == 7)
    for i in range(128):
        make_job(kind=JobKind.DERIVATIVES_MESH, state=JobState.COMPLETED)
        if i not in (7, 127):
            continue
        for kind, source in sources.items():
            # Discovery may advance its cursor. Each comparison starts from the same
            # cursor and preserves the library seeded by the previous iteration.
            with Session(db_session.get_bind()) as session, sql_statements.recording():
                items = source.pending(session, now=now, limit=1)
                source.next_due(session, now=now)
                assert len(items) <= 1, kind
                current = (sql_statements.count, sql_statements.max_bound_parameters)
            if i == 7:
                counts[kind] = current
            else:
                small_count, small_binds = counts[kind]
                assert current[0] <= small_count, kind
                assert current[1] <= small_binds, kind
