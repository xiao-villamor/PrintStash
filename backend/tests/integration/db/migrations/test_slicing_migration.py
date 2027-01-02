"""Rebuild staging and Job checks while preserving pre-existing vault data."""

import hashlib
from datetime import datetime

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    ExternalLibraryTombstone,
    ExternalLibraryTrialDigest,
    File,
    Job,
    JobKind,
    ReconcileCursor,
    SliceRequest,
    StagingLease,
)
from app.db.stored_ids import stored_id
from app.modules.ingestion.staging_leases import create_job_lease
from tests.containers import fresh_postgres_database
from tests.factories import build_file, build_job, build_model, build_user
from tests.factories.migration_rows import orm_writable
from tests.factories.ops import build_external_library

BEFORE = "6bdae09f919d"
AFTER = "b2f1537a9dba"
WITH_DIGEST_INDEX = "87b961fd5125"
WITH_DIGEST_HISTORY = "59bde10d0060"


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def previous_vault(request, sqlite_at_revision, tmp_path):
    if request.param == "sqlite":
        url = sqlite_at_revision(BEFORE)
    else:
        url = fresh_postgres_database("slicing")
        run_migrations(url)
        command.downgrade(_alembic_config(url), BEFORE)
    engine = create_engine(url)
    staged = tmp_path / "intake.stl"
    staged.write_bytes(b"pending upload")
    try:
        with orm_writable(engine), Session(engine) as session:
            owner = build_user(session)
            model = build_model(session)
            revision = build_file(
                session, model, filename="stored.gcode", recommended=True
            )
            job = build_job(session, owner=owner, kind=JobKind.INGESTION_UPLOAD)
            create_job_lease(
                session,
                job_id=job.id,
                owner_user_id=owner.id,
                path=staged,
                size_bytes=staged.stat().st_size,
                sha256=hashlib.sha256(staged.read_bytes()).hexdigest(),
                check_capacity=False,
            )
            session.commit()
            ids = owner.id, revision.id, job.id
        yield _alembic_config(url), engine, ids
    finally:
        engine.dispose()


class TestSlicingMigration:
    def test_history_includes_existing_trial_bytes_once_per_mount(
        self, previous_vault, tmp_path
    ):
        config, engine, _ = previous_vault
        command.upgrade(config, WITH_DIGEST_INDEX)
        with orm_writable(engine), Session(engine) as session:
            first = stored_id(build_external_library(session, tmp_path / "mount"))
            other = stored_id(build_external_library(session, tmp_path / "other"))
            for library in (first, other):
                build_file(
                    session,
                    build_model(session),
                    filename="saved.gcode",
                    external=True,
                    external_library_id=library,
                    manual_promotion_only=True,
                    trashed=True,
                    sha256="d" * 64,
                )
            for reason, digest in (
                ("manual_revision", "d" * 64),
                ("pending_writeback", "e" * 64),
                ("revision_trashed", "f" * 64),
            ):
                session.add(
                    ExternalLibraryTombstone(
                        library_id=first,
                        source_key=f"{reason}.gcode",
                        reason=reason,
                        sha256=digest,
                    )
                )
            session.commit()

        command.upgrade(config, WITH_DIGEST_HISTORY)

        def history():
            with Session(engine) as session:
                rows = session.exec(select(ExternalLibraryTrialDigest))
                return {(row.library_id, row.sha256) for row in rows}

        expected = {(first, "d" * 64), (other, "d" * 64), (first, "e" * 64)}
        assert history() == expected
        with pytest.raises(RuntimeError, match="Cannot discard mounted trial history"):
            command.downgrade(config, WITH_DIGEST_INDEX)
        assert history() == expected

    def test_empty_trial_history_can_be_rolled_back(self, previous_vault):
        config, engine, (_, revision, _) = previous_vault
        command.upgrade(config, WITH_DIGEST_HISTORY)
        command.downgrade(config, WITH_DIGEST_INDEX)
        assert "external_library_trial_digests" not in inspect(engine).get_table_names()

        command.upgrade(config, WITH_DIGEST_HISTORY)

        with Session(engine) as session:
            assert session.get_one(File, revision).is_recommended
            assert not session.exec(select(ExternalLibraryTrialDigest)).all()

    def test_index_roundtrip_preserves_mounted_trial_history(
        self, previous_vault, tmp_path
    ):
        config, engine, _ = previous_vault
        command.upgrade(config, AFTER)
        with orm_writable(engine), Session(engine) as session:
            library = build_external_library(session, tmp_path / "mount")
            for name, cleared in (("current", None), ("earlier", datetime(2026, 1, 2))):
                session.add(
                    ExternalLibraryTombstone(
                        library_id=stored_id(library),
                        source_key=f"{name}.gcode",
                        reason="manual_revision",
                        sha256="d" * 64,
                        cleared_at=cleared,
                    )
                )
            session.commit()

        def history():
            table = ExternalLibraryTombstone
            with Session(engine) as session:
                reservations = session.exec(
                    select(table).order_by(col(table.source_key))
                )
                return [row.model_dump() for row in reservations]

        def indexed():
            return any(
                index["name"] == "ix_external_tombstones_active_digest"
                and index["column_names"] == ["library_id", "sha256"]
                for index in inspect(engine).get_indexes("external_library_tombstones")
            )

        original = history()
        assert len(original) == 2
        assert not indexed()

        command.upgrade(config, WITH_DIGEST_INDEX)
        assert indexed()
        assert history() == original
        command.downgrade(config, AFTER)
        assert not indexed()
        assert history() == original
        command.upgrade(config, WITH_DIGEST_INDEX)
        assert indexed()
        assert history() == original

    def test_preserves_earlier_job_inputs_with_their_revision(self, previous_vault):
        config, engine, (owner, revision_id, job_id) = previous_vault

        command.upgrade(config, AFTER)

        with Session(engine) as session:
            revision = session.get(File, revision_id)
            assert revision is not None
            assert not revision.manual_promotion_only
            assert revision.is_recommended
            job = session.get(Job, job_id)
            assert job is not None
            assert job.kind == JobKind.INGESTION_UPLOAD
            lease = session.exec(
                select(StagingLease).where(StagingLease.job_id == job_id)
            ).one()
            assert lease.slice_filename is None
            assert lease.owner_user_id == owner
            assert lease.sha256 == hashlib.sha256(b"pending upload").hexdigest()
            assert not session.exec(select(SliceRequest)).all()
            assert build_job(session, kind=JobKind.SLICING_SLICE).id
            assert build_job(session, kind=JobKind.SLICING_CLEANUP).id

    def test_rejects_an_ambiguous_staging_owner(self, previous_vault):
        config, engine, (_, _, job_id) = previous_vault
        command.upgrade(config, AFTER)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE staging_leases SET slice_filename='part.stl' WHERE job_id=:job"
                ),
                {"job": job_id},
            )

    def test_refuses_unlinked_completed_results(self, previous_vault):
        config, engine, (owner, revision_id, _) = previous_vault
        command.upgrade(config, AFTER)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO slice_requests "
                    "(id, owner_user_id, owner_auth_version, idempotency_key, model_id, "
                    "design_version_id, source_file_id, stage, plan_json, created_at) "
                    "SELECT 'bad', :owner, 1, 'sample', model_id, design_version_id, "
                    "id, 'completed', '{}', CURRENT_TIMESTAMP FROM files WHERE id=:revision"
                ),
                {"owner": owner, "revision": revision_id},
            )

    def test_rollback_removes_only_slicing_cursors(self, previous_vault):
        config, engine, (_, _, job_id) = previous_vault
        command.upgrade(config, AFTER)
        with Session(engine) as session:
            session.add(ReconcileCursor(source=JobKind.SLICING_CLEANUP))
            session.add(ReconcileCursor(source=JobKind.SLICING_SLICE))
            session.add(
                ReconcileCursor(source=JobKind.INGESTION_UPLOAD, last_pass_submitted=7)
            )
            session.commit()

        command.downgrade(config, BEFORE)
        command.upgrade(config, AFTER)

        with Session(engine) as session:
            kept = session.exec(select(ReconcileCursor)).one()
            assert kept.source == JobKind.INGESTION_UPLOAD
            assert kept.last_pass_submitted == 7
            assert session.get(Job, job_id) is not None

    @pytest.mark.parametrize(
        ("seed", "verify"),
        [
            pytest.param(
                "UPDATE files SET manual_promotion_only = TRUE WHERE id = :revision",
                "SELECT count(*) FROM files WHERE manual_promotion_only",
                id="experimental-revision",
            ),
            pytest.param(
                "UPDATE staging_leases SET job_id = NULL, slice_filename = 'part.stl' "
                "WHERE job_id = :job",
                "SELECT count(*) FROM staging_leases WHERE slice_filename = 'part.stl'",
                id="staged-input",
            ),
            pytest.param(
                "UPDATE jobs SET kind = 'slicing.slice' WHERE id = :job",
                "SELECT count(*) FROM jobs WHERE kind = 'slicing.slice'",
                id="slice-job",
            ),
            pytest.param(
                "INSERT INTO slice_requests "
                "(id, owner_user_id, owner_auth_version, idempotency_key, model_id, "
                "design_version_id, source_file_id, stage, plan_json, created_at) "
                "SELECT 'queued', :owner, 1, 'sample', model_id, design_version_id, "
                "id, 'queued', '{}', CURRENT_TIMESTAMP FROM files WHERE id=:revision",
                "SELECT count(*) FROM slice_requests WHERE id = 'queued'",
                id="request",
            ),
        ],
    )
    def test_rollback_stops_before_losing_slicing_data(
        self, previous_vault, seed, verify
    ):
        config, engine, (owner, revision_id, job_id) = previous_vault
        command.upgrade(config, AFTER)
        with engine.begin() as connection:
            connection.execute(
                text(seed), {"revision": revision_id, "owner": owner, "job": job_id}
            )

        with pytest.raises(
            RuntimeError, match="Cannot downgrade while slicing data exists"
        ):
            command.downgrade(config, BEFORE)

        with engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == AFTER
            )
            assert connection.scalar(text(verify)) == 1

    def test_roundtrip_keeps_vault_triggers_working(self, previous_vault):
        config, engine, (_, revision_id, _) = previous_vault
        command.upgrade(config, AFTER)

        command.downgrade(config, BEFORE)
        assert "slice_requests" not in inspect(engine).get_table_names()
        command.upgrade(config, AFTER)

        with Session(engine) as session:
            revision = session.get(File, revision_id)
            assert revision is not None
            revision.revision_label = "Still usable"
            session.commit()
            assert revision.is_recommended
            assert revision.revision_label == "Still usable"
