"""Slicing tests share a completed preview bound to a mirrored Library."""

import hashlib

import pytest

from app.core.config import _overlay
from app.db.models import ExternalLibraryCollectionMode, SliceStage
from app.modules.administration import runtime_config
from app.modules.slicing import service
from tests.factories.meshes import box_stl
from tests.factories.slicing import CONFIG, RUNNER, slice_plan


@pytest.fixture
def mounted_preview(
    db_session,
    make_user,
    make_model,
    make_file,
    make_external_library,
    make_collection,
    work_engine,
    tmp_path,
):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    runtime_config.set_external_libraries_enabled(db_session, True)
    root = tmp_path / "mount"
    root.mkdir()
    library = make_external_library(
        root,
        writeback_enabled=True,
        collection_mode=ExternalLibraryCollectionMode.MIRROR,
    )
    collection = make_collection("Clamps", parent=make_collection("Parts"))
    model = make_model(collection=collection)
    mesh = root / "Parts" / "Clamps" / "clip.stl"
    mesh.parent.mkdir(parents=True)
    data = box_stl(10, 12, 14)
    mesh.write_bytes(data)
    source = make_file(
        model,
        filename=mesh.name,
        path=str(mesh),
        external=True,
        external_library_id=library.id,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    actor = make_user(superuser=True)
    plan = slice_plan(model.id, source.design_version_id, source.id, source.sha256)
    queued = service.create(db_session, actor, plan, "nas")
    work_engine.drain()
    preview = service.get(db_session, actor, queued.id)
    assert preview.stage == SliceStage.COMPLETED
    return actor, preview, library, root
