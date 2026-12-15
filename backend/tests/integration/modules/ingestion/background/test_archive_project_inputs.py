"""An archive Job may settle absent project inputs at creation only."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    DerivativeRegeneration,
    DerivativeState,
    File,
    IngestRequestKind,
)
from app.db.session import get_session_factory
from app.modules.derivatives import kinds, policy, records
from app.modules.ingestion import background
from tests.factories.content import zip_bytes
from tests.factories.ops import build_job_context

PLAIN = {"3D/part.model": b"<model/>"}
PROJECT = {
    "Metadata/model_settings.config": b"<config/>",
    "Metadata/project_settings.config": b"{}",
}


@pytest.fixture
def import_members(make_user, make_ingest_request, tmp_path, local_storage):
    actor = make_user("project-archive", superuser=True)

    def run(members):
        request = make_ingest_request(
            actor,
            kind=IngestRequestKind.ARCHIVE_SELECTION,
            selection_json=json.dumps({"_entry_identity_version": 1}),
        )
        source = tmp_path / "parts.zip"
        source.write_bytes(zip_bytes(members))
        background.run_archive_selection(
            job_context=build_job_context(request.job_id),
            archive=source,
            archive_name=source.name,
            names=list(members),
            layers=1,
            archive_folders=frozenset(),
            collection=None,
            tags=None,
            source_url=None,
            actor_user_id=actor.id,
            session_factory=get_session_factory(),
        )

    return run


def _files(session):
    return {f.original_filename: f for f in session.exec(select(File))}


class TestRunArchiveSelection:
    def test_records_both_missing_project_inputs_with_sealed_archive_members(
        self,
        import_members,
    ):
        import_members(
            {"plain.3MF": zip_bytes(PLAIN), "project.3mf": zip_bytes(PROJECT)}
        )

        with get_session_factory().scoped_session() as session:
            files = _files(session)
            plain = files["plain.3MF"]
            rows = records.rows_for(session, plain)
            assert set(rows) == {DerivativeKind.PLATES, DerivativeKind.PROJECT_PROFILE}
            for kind, reason in (
                (DerivativeKind.PLATES, "no_plate_layout"),
                (DerivativeKind.PROJECT_PROFILE, "no_project_settings"),
            ):
                row = rows[kind]
                assert row.recipe_version == kinds.recipes_for(plain)[kind]
                assert (
                    row.state,
                    row.attempts,
                    row.failure_reason,
                    row.attempt_token,
                ) == (
                    DerivativeState.SKIPPED,
                    1,
                    reason,
                    None,
                )
            assert not records.rows_for(session, files["project.3mf"])

    def test_keeps_disabled_project_readers_pending(self, import_members, db_session):
        policy.update(db_session, {policy.SettingName.MESH: False})
        import_members({"off.3mf": zip_bytes(PLAIN)})

        with get_session_factory().scoped_session() as session:
            assert not records.rows_for(session, _files(session)["off.3mf"])

    def test_keeps_ambiguous_project_directories_pending(self, import_members):
        members = {
            "damaged.3mf": b"damaged",
            "ambiguous.3mf": zip_bytes({**PLAIN, "3D/PART.model": b"<other/>"}),
            "alias.3mf": zip_bytes({"metadata/PROJECT_SETTINGS.config": b"{}"}),
            "partial.3mf": zip_bytes({"Metadata/model_settings.config": b"<config/>"}),
            "profile.3mf": zip_bytes({"Metadata/project_settings.config": b"{}"}),
            "toolpath.gcode.3mf": zip_bytes(PLAIN),
            "wide.3mf": zip_bytes(
                {str(i) + "a" * 250: b"x" for i in range(256)}, compress=False
            ),
        }
        import_members(members)

        with get_session_factory().scoped_session() as session:
            files = _files(session)
            for name in members:
                assert not records.rows_for(session, files[name])

    def test_rolls_back_project_evidence_with_its_artifact(
        self, import_members, monkeypatch
    ):
        from app.modules.derivatives import jobs

        attempted = []
        nudge = jobs.nudge_with_commit

        def reject_after_flush(session, file_row, **kwargs):
            nudge(session, file_row, **kwargs)
            session.flush()
            attempted.extend(records.rows_for(session, file_row))
            raise OSError("transaction interrupted")

        monkeypatch.setattr(jobs, "nudge_with_commit", reject_after_flush)
        import_members({"interrupted.3mf": zip_bytes(PLAIN)})

        assert set(attempted) == {DerivativeKind.PLATES, DerivativeKind.PROJECT_PROFILE}
        with get_session_factory().scoped_session() as session:
            assert "interrupted.3mf" not in _files(session)
            assert not session.exec(select(ArtifactDerivative)).all()

    @pytest.mark.parametrize("external", [False, True])
    def test_ignores_unbound_or_externally_mutable_project_evidence(
        self, external, db_session, make_file, make_model, tmp_path
    ):
        from app.modules.derivatives import jobs
        from app.modules.media.three_mf_preview import inspect_project_directory

        source = tmp_path / "part.3mf"
        source.write_bytes(zip_bytes(PLAIN))
        artifact = make_file(make_model(), filename=source.name, external=external)
        sha256 = artifact.sha256 if external else "d" * 64
        proof = inspect_project_directory(source, sha256=sha256)
        assert proof is not None
        jobs.nudge_with_commit(db_session, artifact, project_absence=proof)
        db_session.commit()

        assert not records.rows_for(db_session, artifact)

    def test_reopens_a_skipped_project_after_regeneration(self, import_members):
        import_members({"reset.3mf": zip_bytes(PLAIN)})
        with get_session_factory().scoped_session() as session:
            file = _files(session)["reset.3mf"]
            recipes = {
                k: kinds.recipes_for(file)[k]
                for k in (DerivativeKind.PLATES, DerivativeKind.PROJECT_PROFILE)
            }
            assert not records.needed(session, file, recipes, now=utcnow())
            later = utcnow() + timedelta(seconds=1)
            session.add(
                DerivativeRegeneration(kind=DerivativeKind.PLATES, requested_at=later)
            )
            session.commit()

            assert records.needed(session, file, recipes, now=later) == {
                DerivativeKind.PLATES
            }
