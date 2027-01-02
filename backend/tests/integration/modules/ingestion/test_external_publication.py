"""Ordinary mounted uploads remain discoverable after a refused Artifact commit.

Removing those bytes during cleanup would lose a user's only copy on the mount.
"""

import errno
import hashlib
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.db.models import File, FileType
from app.modules.ingestion import ingestion
from app.modules.sources import external_library
from tests.factories.meshes import box_stl


class TestPersistArtifact:
    @pytest.mark.parametrize("hardlinks", [True, False])
    def test_keeps_an_ordinary_writeback_available_to_discovery(
        self,
        db_session: Session,
        local_storage,
        make_model,
        make_external_library,
        tmp_path: Path,
        hardlinks: bool,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if not hardlinks:
            monkeypatch.setattr(
                os, "link", Mock(side_effect=PermissionError(errno.EPERM, "no links"))
            )
        nas = tmp_path / "source"
        nas.mkdir()
        library = make_external_library(nas, writeback_enabled=True)
        model = make_model()
        staged = tmp_path / "bracket.stl"
        contents = box_stl(5, 6, 8)
        staged.write_bytes(contents)
        destination = nas / staged.name
        matching = select(File).where(File.path == str(destination))
        command = ingestion.ArtifactCommand(
            model=model,
            staged_path=staged,
            original_filename=staged.name,
            file_type=FileType.STL,
            blob_hash=hashlib.sha256(contents).hexdigest(),
            design=ingestion.SourceDesign(model.hash),
            destination=ingestion.ExternalWriteback(str(destination), library.id),
        )

        def refuse(session):
            if session.exec(matching).first() is not None:
                raise RuntimeError("refused")

        event.listen(db_session, "before_commit", refuse)

        with pytest.raises(RuntimeError, match="refused"):
            ingestion.persist_artifact(db_session, command)

        event.remove(db_session, "before_commit", refuse)
        assert not db_session.exec(matching).all()
        assert destination.read_bytes() == contents
        assert external_library.scan_library(library.id)["added"] == 1
        assert db_session.exec(matching).one().sha256 == command.blob_hash
