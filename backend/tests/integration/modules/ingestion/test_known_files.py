"""Where bytes the library already holds are placed, below the API.

The routes prove what a person sees. These prove what the API cannot reach: two
uploads of the same bytes racing each other, an upload interrupted between its
Model and its File, and a new Model that never appears for a refused upload.
"""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.errors import OperationError
from app.db.models import File, FileType, Model
from app.db.scopes import live
from app.db.session import SQLiteSessionFactory, _set_sqlite_pragmas
from app.modules.ingestion import ingestion
from tests.factories import content


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    del local_storage


def _staged(tmp_path: Path, name: str, data: bytes, **options):
    path = tmp_path / name
    path.write_bytes(data)
    return ingestion.StagedArtifact(
        path, name, Path(name).stem, FileType(path.suffix[1:]), **options
    )


@pytest.fixture
def separate_database(tmp_path):
    """A database file two threads can open, unlike the in-memory test one."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'race.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


class TestCommitStagedArtifact:
    def test_two_uploads_of_the_same_bytes_at_once_store_one_file(
        self, tmp_path, separate_database
    ) -> None:
        data = content.binary_stl(triangles=7)
        factory = SQLiteSessionFactory(separate_database)
        start = threading.Barrier(2)

        def commit(index: int) -> ingestion.CommitOutcome:
            artifact = _staged(tmp_path, f"click-{index}.stl", data)
            start.wait(timeout=10)
            return ingestion.commit_staged_artifact(
                artifact, ingestion_key=f"click-{index}", session_factory=factory
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(commit, range(2)))

        assert len({outcome.file_id for outcome in outcomes}) == 1
        assert sorted(outcome.deduplicated for outcome in outcomes) == [False, True]
        with Session(separate_database) as session:
            assert len(session.exec(select(File)).all()) == 1

    def test_an_interrupted_upload_is_completed_in_the_model_it_created(
        self, db_session: Session, tmp_path
    ) -> None:
        data = content.binary_stl(triangles=7)
        begun, _created = ingestion.resolve_or_create_model(
            db_session, dedup_hash=hashlib.sha256(data).hexdigest(), model_name="Begun"
        )

        outcome = ingestion.commit_staged_artifact(
            _staged(tmp_path, "begun.stl", data), ingestion_key="resumed"
        )

        assert outcome.model_id == begun.id
        assert outcome.deduplicated is False

    def test_a_refused_upload_leaves_no_model_behind(
        self, db_session: Session, tmp_path, make_model, make_file
    ) -> None:
        data = content.binary_stl(triangles=7)
        digest = hashlib.sha256(data).hexdigest()
        trashed = make_model("Trashed", trashed=True, hash=digest)
        make_file(trashed, file_type=FileType.STL, sha256=digest)

        before = db_session.exec(select(Model).where(live(Model))).all()

        with pytest.raises(OperationError, match="upload_in_trash"):
            ingestion.commit_staged_artifact(
                _staged(tmp_path, "again.stl", data), ingestion_key="refused"
            )

        db_session.expire_all()
        assert db_session.exec(select(Model).where(live(Model))).all() == before
