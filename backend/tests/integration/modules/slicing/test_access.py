"""Slice input authority follows an exact live Artifact on an open Design Version."""

import pytest

from app.core.errors import OperationError
from app.db.models import CollectionRole
from app.modules.slicing import access
from app.schemas.slicing import MAX_SOURCE_BYTES
from tests.factories.library import build_design_version


def _read(session, user, source, **changes):
    identity = {
        "model_id": source.model_id,
        "design_version_id": source.design_version_id,
        "source_file_id": source.id,
        "source_sha256": source.sha256,
    }
    return access.source(session, user, **{**identity, **changes})


class TestSource:
    def test_keeps_the_selected_non_active_design_version(
        self, db_session, make_user, make_file, make_model
    ):
        actor = make_user(superuser=True)
        model = make_model()
        source = make_file(model, filename="first.stl", size_bytes=134)
        current = build_design_version(db_session, model, activate=True)

        chosen = _read(db_session, actor, source)

        assert chosen.id == source.id
        assert chosen.design_version_id != current.id

    @pytest.mark.parametrize(
        "change",
        [
            {"model_id": 123456},
            {"design_version_id": 56789},
            {"source_file_id": 56789},
            {"source_sha256": "f" * 64},
        ],
        ids=["model", "design-version", "source", "digest"],
    )
    def test_refuses_mismatched_artifact_identity(
        self, db_session, make_user, make_file, make_model, change
    ):
        actor = make_user(superuser=True)
        source = make_file(make_model(), filename="first.stl", size_bytes=134)

        with pytest.raises(OperationError, match="slicing_stale|model_not_found"):
            _read(db_session, actor, source, **change)

    @pytest.mark.parametrize(
        ("filename", "size"),
        [("first.gcode", 134), ("cube.stl", 1), ("cube.stl", MAX_SOURCE_BYTES + 1)],
        ids=["not-stl", "truncated", "oversize"],
    )
    def test_refuses_unusable_source(
        self, db_session, make_user, make_file, make_model, filename, size
    ):
        actor = make_user(superuser=True)
        source = make_file(make_model(), filename=filename, size_bytes=size)

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            _read(db_session, actor, source)

    def test_refuses_a_viewer(
        self, db_session, make_user, make_file, make_model, make_collection, grant_role
    ):
        actor = make_user()
        collection = make_collection()
        grant_role(actor, collection, CollectionRole.VIEW)
        source = make_file(
            make_model(collection=collection), filename="cube.stl", size_bytes=134
        )

        with pytest.raises(OperationError, match="collection_permission_denied"):
            _read(db_session, actor, source)

    @pytest.mark.parametrize(
        ("trash_model", "trash_file", "archived", "error"),
        [
            (True, False, False, "model_not_found"),
            (False, True, False, "slicing_stale"),
            (False, False, True, "design_version_archived"),
        ],
        ids=["trashed-model", "trashed-source", "archived-design"],
    )
    def test_refuses_a_removed_source(
        self,
        db_session,
        make_user,
        make_file,
        make_model,
        trash_model,
        trash_file,
        archived,
        error,
    ):
        actor = make_user(superuser=True)
        model = make_model(trashed=trash_model)
        version = build_design_version(
            db_session, model, archived=archived, activate=False
        )
        source = make_file(
            model,
            design_version=version,
            filename="cube.stl",
            size_bytes=134,
            trashed=trash_file,
        )

        with pytest.raises(OperationError, match=error):
            _read(db_session, actor, source)
