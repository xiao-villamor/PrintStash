"""A sliced 3MF without geometry must settle every claimed mesh output."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from sqlmodel import select

from app.db.models import ArtifactDerivative, DerivativeKind, DerivativeState, FileType
from app.modules.derivatives import policy, producers
from tests.factories.content import png
from tests.fixtures.three_mf_projects import build_sliced_project


class TestSlicedOutputs:
    @pytest.mark.parametrize("with_cover", [False, True])
    def test_meshless_archive_skips_rendering_and_keeps_metadata(
        self, db_session, stored, with_cover
    ):
        policy.update(
            db_session,
            {
                policy.SettingName.PREVIEWS: True,
                policy.SettingName.RECREATE_EMBEDDED_COVERS: True,
            },
        )
        stream = BytesIO(build_sliced_project())
        with ZipFile(stream, "a") as archive:
            archive.writestr("3D/3dmodel.model", "<model/>")
            if with_cover:
                archive.writestr("Metadata/plate_1.png", png(width=128, height=128))
        file = stored("plates.3mf", stream.getvalue(), file_type=FileType.THREE_MF)
        result = producers.derive_mesh(file.id)
        expected = {
            DerivativeKind.THUMBNAIL: DerivativeState.READY
            if with_cover
            else DerivativeState.SKIPPED,
            DerivativeKind.PREVIEWS: DerivativeState.SKIPPED,
            DerivativeKind.METADATA: DerivativeState.READY,
        }
        assert result.kinds == expected
        db_session.expire_all()
        assert {
            row.kind: row.state
            for row in db_session.exec(
                select(ArtifactDerivative).where(ArtifactDerivative.file_id == file.id)
            )
        } == expected
