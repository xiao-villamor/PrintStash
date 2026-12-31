"""A batch restore waits for a purge that got to one of its Models first.

The batch reads its Models, decides, then writes. On PostgreSQL a plain read does not
wait for a purge that already claimed a row and has not committed, so the batch would
write a live Model over a claim whose bytes are being removed. Reading the rows for
update makes it wait, see the claim, and leave that Model alone.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session

from app.db.migrate import run_migrations
from app.db.models import Model, User
from app.db.session import create_engine
from app.db.url import normalize_database_url
from app.modules.library import trash
from app.modules.library.commands import batch_restore_models
from app.schemas.models import ModelBatchRestore, ModelBatchResult
from tests.containers import fresh_postgres_database
from tests.factories import build_model, build_user


@pytest.fixture
def engine() -> Iterator[Engine]:
    url = normalize_database_url(fresh_postgres_database("batch_restore"))
    run_migrations(url)
    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


def _wait_for_lock_waiter(engine: Engine) -> None:
    deadline = monotonic() + 15
    with engine.connect() as probe:
        while not probe.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
        ).scalar_one():
            assert monotonic() < deadline, "the restore never waited for the purge"


class TestBatchRestoreOnPostgres:
    def test_waits_for_a_purge_that_claimed_one_model(self, engine: Engine) -> None:
        with Session(engine) as session:
            actor_id = build_user(session, superuser=True).id
            purging_id = build_model(session, "Purging", trashed=True).id
            other_id = build_model(session, "Other", trashed=True).id
        assert purging_id is not None and other_id is not None

        def restore() -> ModelBatchResult:
            with Session(engine) as session:
                return batch_restore_models(
                    ModelBatchRestore(model_ids=[purging_id, other_id]),
                    session.get_one(User, actor_id),
                    session,
                )

        with Session(engine) as purge, ThreadPoolExecutor(max_workers=1) as pool:
            trash._claim_purge(purge, purge.get_one(Model, purging_id))
            answer = pool.submit(restore)
            try:
                _wait_for_lock_waiter(engine)
            finally:
                purge.commit()
            result = answer.result(timeout=30)

        assert result.succeeded_ids == [other_id]
        assert [(row.model_id, row.reason) for row in result.failed] == [
            (purging_id, "storage_cleanup_blocked")
        ]
        with Session(engine) as session:
            assert session.get_one(Model, purging_id).deleted_at is not None
            assert session.get_one(Model, other_id).deleted_at is None
