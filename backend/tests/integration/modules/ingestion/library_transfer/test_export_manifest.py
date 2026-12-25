"""An exported manifest says what the person can see, and nothing else.

The archive leaves the installation, so a composition in a Collection the person has no
access to must not travel in it. Values are written in the plain form that the import
shapes accept.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    FileRevisionStatus,
)
from app.modules.ingestion.library_transfer import (
    export_manifest,
    library_export,
)
from tests.factories import (
    build_collection,
    build_multipart_model,
    build_user,
    grant_collection_role,
)
from tests.factories.manufacturing import build_multipart_model_choice
from tests.factories.protocols import MakeModel, MakeMultipartPart
from tests.integration.modules.ingestion.library_transfer._archives import (
    seed_library,
)


class TestJsonValue:
    def test_serializes_archive_scalar_values(self) -> None:
        assert (
            export_manifest._json_value(FileRevisionStatus.KNOWN_GOOD) == "known_good"
        )
        timestamp = utcnow()
        assert export_manifest._json_value(timestamp) == timestamp.isoformat()
        marker = object()
        assert export_manifest._json_value(marker) is marker


class TestPortableCompositions:
    def test_non_superuser_archive_omits_unassigned_compositions(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        del auth_headers
        seed_library(db_session, tmp_path)
        build_multipart_model(db_session, "Private assembly")
        reader = build_user(db_session, "archive-reader")

        archive_path = library_export.create_archive(db_session, reader)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            assert manifest["multipart_models"] == []
        finally:
            archive_path.unlink(missing_ok=True)

    def test_collection_reader_archive_includes_shared_compositions(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        make_model: MakeModel,
        make_multipart_part: MakeMultipartPart,
    ) -> None:
        del auth_headers
        _user, model, _mesh = seed_library(db_session, tmp_path)
        collection = build_collection(db_session, "Shared shelf")
        model.collection_id = collection.id
        db_session.add(model)
        private = make_model("Private cover")
        aggregate = build_multipart_model(
            db_session,
            "Shared assembly",
            collection=collection,
            cover_model_id=private.id,
        )
        part = make_multipart_part(aggregate, "Base")
        build_multipart_model_choice(db_session, part, private)
        build_multipart_model_choice(db_session, part, model, sort_order=1)
        reader = build_user(db_session, "shared-reader")
        grant_collection_role(db_session, reader, collection)
        db_session.commit()

        archive_path = library_export.create_archive(db_session, reader)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            (composition,) = manifest["multipart_models"]
            assert composition["source_id"] == aggregate.id
            assert composition["parts"] == [
                {"name": "Base", "choices": [{"model_source_id": model.id}]}
            ]
            assert "cover_model_source_id" not in composition
        finally:
            archive_path.unlink(missing_ok=True)
