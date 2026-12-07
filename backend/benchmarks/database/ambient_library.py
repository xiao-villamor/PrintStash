"""Run ordinary SQLite integration scenarios with an additional populated library.

Use -p benchmarks.database.ambient_library --ambient-models=12 (then 120).
A test's own users, grants and operation-specific data are still built normally.
Subjects in the additional tree have no grants. An administrator sees them.
"""

import hashlib
from datetime import timedelta

import pytest
from sqlalchemy import insert
from sqlmodel import col, select


def pytest_addoption(parser):
    parser.addoption("--ambient-models", type=int, required=True)


@pytest.fixture(autouse=True)
def _populate_other_library(_patch_engine, db_session, request):
    from app.core.config import settings
    from app.core.time import utcnow
    from app.db.models import (
        Document,
        DocumentKind,
        File,
        FileType,
        Metadata,
        Model,
        PrintJob,
        PrintJobState,
    )
    from tests.factories.library_scale import build_library_at_scale

    size = request.config.getoption("--ambient-models")
    url = db_session.get_bind().url
    if url.drivername != "sqlite" or url.database not in (None, ":memory:"):
        raise ValueError("the ambient library requires the in-memory pytest database")
    if size < 8:
        raise ValueError("use at least eight Models for two populated folders")
    tree = build_library_at_scale(
        db_session,
        collections=max(2, size // 5),
        models=size,
        multipart_models=max(1, size // 10),
    )
    models = db_session.exec(
        select(col(Model.id))
        .where(col(Model.collection_id).in_(tree.collection_ids))
        .order_by(col(Model.id))
    ).all()
    when = utcnow() - timedelta(days=180)
    files, docs = [], []
    root = settings.data_dir / "audit-neighbors"
    root.mkdir(exist_ok=True, parents=True)
    for i, model_id in enumerate(models):
        name = f"fixture-{i}.gcode"
        data = f"; synthetic PrintStash history {i}\n".encode()
        key = f"audit-neighbors/{name}"
        (root / name).write_bytes(data)
        files.append(
            dict(
                model_id=model_id,
                original_filename=name,
                file_type=FileType.GCODE,
                version=1,
                path=key,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                uploaded_at=when,
                deleted_at=when if i % 20 == 19 else None,
            )
        )
        docs.append(
            dict(
                name=f"Fixture guide {i}",
                kind=DocumentKind.MARKDOWN,
                body="demo " * 200,
                collection_id=tree.collection_ids[
                    0 if i % 5 else i % len(tree.collection_ids)
                ],
                updated_at=when,
                deleted_at=when if i % 10 == 9 else None,
            )
        )
    ids = (
        db_session.execute(
            insert(File).returning(col(File.id), sort_by_parameter_order=True), files
        )
        .scalars()
        .all()
    )
    db_session.execute(insert(Document), docs)
    db_session.execute(
        insert(Metadata),
        [
            dict(file_id=f, material_type="PLA" if i % 5 else "PETG")
            for i, f in enumerate(ids)
        ],
    )
    db_session.execute(
        insert(PrintJob),
        [
            dict(
                file_id=f,
                model_id=m,
                printer_name="Fixture printer",
                remote_filename=r["original_filename"],
                created_at=when + timedelta(minutes=i),
                finished_at=when + timedelta(minutes=i + 1),
                state=PrintJobState.COMPLETED if i % 10 else PrintJobState.FAILED,
            )
            for i, (f, m, r) in enumerate(zip(ids, models, files, strict=True))
        ],
    )
    db_session.commit()
