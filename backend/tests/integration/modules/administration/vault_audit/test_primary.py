"""Primary audits skip trash without losing other findings or querying per blob."""

import pytest
from sqlmodel import col, select

from app.db.models import DocumentKind, VaultAuditFinding, VaultAuditRunState
from app.modules.administration import vault_audit
from app.modules.storage.storage_utils import OwnedBlob


class TestLivePrimaryBlobs:
    @pytest.mark.parametrize(
        ("kinds", "count", "queries"),
        [
            ((), 0, 0),
            (("model_cover",), 1, 0),
            (("file",), 1, 1),
            (("file",), 2000, 1),
            (("document",), 2000, 1),
            (("file", "document"), 2000, 2),
        ],
    )
    def test_bounds_primary_liveness_queries(
        self, db_session, sql_statements, kinds, count, queries
    ):
        blobs = [
            OwnedBlob(f"{kind}-{i}", kind, i)
            for i in range(1, count + 1)
            for kind in kinds
        ]

        with sql_statements.recording():
            retained = vault_audit._live_primary_blobs(db_session, blobs)

        assert retained == blobs
        assert sql_statements.count == queries
        assert sql_statements.max_bound_parameters <= 2


class TestCheckPrimary:
    def test_reports_live_primary_blobs_in_snapshot_order(
        self,
        db_session,
        make_user,
        make_audit_run,
        make_model,
        make_file,
        make_document,
    ):
        run = make_audit_run(
            make_user(superuser=True), state=VaultAuditRunState.RUNNING
        )
        model = make_model()
        live_file = make_file(model)
        deleted_file = make_file(model, trashed=True)
        hidden_file = make_file(make_model(trashed=True))
        deleted_manual = make_document(kind=DocumentKind.PDF, trashed=True)
        manual = make_document(kind=DocumentKind.PDF)
        artifact = OwnedBlob("live.stl", "file", live_file.id)
        blobs = [
            OwnedBlob("manual.pdf", "document", manual.id),
            OwnedBlob("deleted.stl", "file", deleted_file.id),
            artifact,
            OwnedBlob("source.webp", "model_source_cover", deleted_file.id),
            OwnedBlob("gone.pdf", "document", -1),
            OwnedBlob("hidden.stl", "file", hidden_file.id),
            OwnedBlob("cover.webp", "model_cover", hidden_file.model_id),
            OwnedBlob("deleted.pdf", "document", deleted_manual.id),
            OwnedBlob("multipart.webp", "multipart_model_cover", deleted_manual.id),
            OwnedBlob("gone.stl", "file", -1),
            OwnedBlob("future.bin", "future_kind", deleted_file.id),
            artifact,
        ]

        assert vault_audit._check_primary(db_session, run, blobs)

        findings = db_session.exec(
            select(VaultAuditFinding)
            .where(VaultAuditFinding.run_id == run.id)
            .order_by(col(VaultAuditFinding.id))
        ).all()
        assert {row.code for row in findings} == {"owned_blob_missing"}
        assert [row.resource_identifier for row in findings] == [
            "manual.pdf",
            "live.stl",
            "source.webp",
            "gone.pdf",
            "cover.webp",
            "multipart.webp",
            "gone.stl",
            "future.bin",
            "live.stl",
        ]
