"""Print photos and reviews upgrade a populated vault and leave its triggers alone."""

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    NotificationChannel,
    Printer,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
)
from tests.containers import fresh_postgres_database
from tests.factories.analytics import build_statistics_vault
from tests.factories.migration_rows import orm_writable, seed_schema_row

_PREVIOUS = "39a518949a92"
_REVISION = "af7786d70197"
_NEW_TABLES = {
    "automatic_promotions",
    "print_photo_requests",
    "print_photos",
    "print_reviews",
}


def _triggers(engine: Engine) -> set[tuple[str, str]]:
    query = {
        "sqlite": "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'",
        "postgresql": (
            "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal"
        ),
    }[engine.dialect.name]
    with engine.connect() as connection:
        return {(name, sql) for name, sql in connection.execute(text(query))}


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def previous_vault(request, tmp_path):
    """URL, engine and completed job id of a vault at the previous revision."""
    url = (
        f"sqlite:///{tmp_path / 'vault.db'}"
        if request.param == "sqlite"
        else fresh_postgres_database("print_photos")
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, _PREVIOUS)
    else:
        command.upgrade(config, _PREVIOUS)
    engine = create_engine(url)
    with orm_writable(engine, seed_printers=True), Session(engine) as session:
        job_id = build_statistics_vault(session).manual.id
    with engine.begin() as connection:
        seed_schema_row(
            connection,
            "notification_channels",
            name="Workshop",
            target="WEBHOOK",
            config_json="{}",
            events_json="[]",
        )
    yield config, engine, job_id
    engine.dispose()


class TestUpgrade:
    def test_existing_channel_keeps_sending_text(self, previous_vault) -> None:
        config, engine, _ = previous_vault

        command.upgrade(config, _REVISION)

        with Session(engine) as session:
            assert session.exec(select(NotificationChannel.include_photo)).all() == [
                False
            ]

    def test_existing_printer_photographs_its_prints(self, previous_vault) -> None:
        config, engine, _ = previous_vault

        command.upgrade(config, _REVISION)

        with Session(engine) as session:
            assert set(session.exec(select(Printer.photo_on_finish))) == {True}

    def test_existing_print_has_no_verdict(self, previous_vault) -> None:
        config, engine, job_id = previous_vault

        command.upgrade(config, _REVISION)

        with Session(engine) as session:
            state = session.exec(select(PrintJob.state).where(PrintJob.id == job_id))
            assert state.one() is PrintJobState.COMPLETED
            assert session.get(PrintReview, job_id) is None

    def test_verdict_reaches_the_analytics_outbox(self, previous_vault) -> None:
        config, engine, job_id = previous_vault
        command.upgrade(config, _REVISION)
        key = (AnalyticsFactKind.PRINT_JOB, job_id)
        with Session(engine) as session:
            baseline = session.get_one(AnalyticsChange, key).revision
            session.add(PrintReview(job_id=job_id, verdict=PrintVerdict.BAD))

            session.commit()

            assert session.get_one(AnalyticsChange, key).revision == baseline + 1

    def test_good_verdict_rejects_a_failure_cause(self, previous_vault) -> None:
        config, engine, job_id = previous_vault
        command.upgrade(config, _REVISION)

        with (
            pytest.raises(IntegrityError, match="review_reason_bad"),
            engine.begin() as connection,
        ):
            connection.execute(
                text(
                    "INSERT INTO print_reviews (job_id, verdict, failure_category, reviewed_at)"
                    " VALUES (:job, 'good', 'clog', CURRENT_TIMESTAMP)"
                ),
                {"job": job_id},
            )


class TestDowngrade:
    def test_restores_the_triggers_of_the_previous_revision(
        self, previous_vault
    ) -> None:
        config, engine, _ = previous_vault
        before = _triggers(engine)
        command.upgrade(config, _REVISION)

        command.downgrade(config, _PREVIOUS)

        assert _triggers(engine) == before

    def test_second_upgrade_installs_the_same_triggers(self, previous_vault) -> None:
        config, engine, _ = previous_vault
        command.upgrade(config, _REVISION)
        upgraded = _triggers(engine)
        command.downgrade(config, _PREVIOUS)

        command.upgrade(config, _REVISION)

        assert _triggers(engine) == upgraded

    def test_removes_the_photo_tables(self, previous_vault) -> None:
        config, engine, _ = previous_vault
        command.upgrade(config, _REVISION)

        command.downgrade(config, _PREVIOUS)

        assert not _NEW_TABLES & set(inspect(engine).get_table_names())

    def test_discards_photo_work_the_previous_release_cannot_run(
        self, previous_vault
    ) -> None:
        config, engine, _ = previous_vault
        command.upgrade(config, _REVISION)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO reconcile_cursors"
                    " (source, last_pass_submitted, last_pass_deferred)"
                    " VALUES ('printing.finish_photo', 0, 0)"
                )
            )

        command.downgrade(config, _PREVIOUS)

        with engine.connect() as connection:
            assert (
                connection.scalar(
                    text(
                        "SELECT count(*) FROM reconcile_cursors"
                        " WHERE source = 'printing.finish_photo'"
                    )
                )
                == 0
            )
