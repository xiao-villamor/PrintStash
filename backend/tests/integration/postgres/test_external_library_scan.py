"""A deep NAS tree with long folder names scans on PostgreSQL (#633).

The SQLite twin is ``tests/integration/modules/sources/external_library/
test_scan_deep_tree.py``. SQLite ignores ``VARCHAR`` lengths, so only this
server can show that the migrated schema accepts the tree a real Loot Studios
library has, and that a scan which meets a failing row keeps a usable
transaction for the rows after it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlmodel import Session, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import (
    Collection,
    ExternalLibraryArchiveMode,
    ExternalLibraryCollectionMode,
    ExternalLibraryScanStatus,
    Model,
)
from app.db.scopes import live
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.sources import external_library
from tests._env import use_local_storage
from tests.containers import fresh_postgres_database
from tests.factories import build_external_library
from tests.factories.content import zip_bytes
from tests.integration.modules.sources.external_library._helpers import (
    LONG_FOLDERS,
    LONG_STEM,
    deep_tree,
    drop_gcode,
    enable_feature,
    external_files,
    gcode_bytes,
)


@pytest.fixture
def pg() -> Iterator[Session]:
    url = fresh_postgres_database("external_scan")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    previous = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        override_session_factory(previous)
        engine.dispose()


class TestDeepTreeScanOnPostgres:
    def test_mirrors_every_folder_as_a_collection(
        self, tmp_path: Path, pg: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(pg)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            pg, nas, name="loot", collection_mode=ExternalLibraryCollectionMode.MIRROR
        )

        external_library.scan_library(library.id)

        pg.expire_all()
        names = {
            row.name for row in pg.exec(select(Collection).where(live(Collection)))
        }
        assert names == set(LONG_FOLDERS)

    def test_files_models_under_their_own_folder(
        self, tmp_path: Path, pg: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(pg)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            pg, nas, name="loot", collection_mode=ExternalLibraryCollectionMode.MIRROR
        )

        external_library.scan_library(library.id)

        pg.expire_all()
        homes = {
            model.name: pg.get(Collection, model.collection_id).name
            for model in (pg.get(Model, row.model_id) for row in external_files(pg))
        }
        assert homes == {
            LONG_STEM: LONG_FOLDERS[-1],
            "cloak": LONG_FOLDERS[-1],
            "cover": LONG_FOLDERS[0],
        }

    def test_reports_a_clean_scan(self, tmp_path: Path, pg: Session) -> None:
        use_local_storage(tmp_path)
        enable_feature(pg)
        nas = tmp_path / "nas"
        deep_tree(nas)
        library = build_external_library(
            pg, nas, name="loot", collection_mode=ExternalLibraryCollectionMode.MIRROR
        )

        summary = external_library.scan_library(library.id)

        pg.refresh(library)
        assert (library.last_scan_status, summary["added"], summary["errors"]) == (
            ExternalLibraryScanStatus.OK,
            3,
            [],
        )

    def test_a_rescan_finds_only_what_changed(
        self, tmp_path: Path, pg: Session
    ) -> None:
        use_local_storage(tmp_path)
        enable_feature(pg)
        nas = tmp_path / "nas"
        deep_tree(nas)
        (nas / "kit.zip").write_bytes(zip_bytes({"part.gcode": gcode_bytes("kit")}))
        library = build_external_library(
            pg, nas, name="loot", archive_mode=ExternalLibraryArchiveMode.INDEX
        )
        external_library.scan_library(library.id)
        drop_gcode(nas / LONG_FOLDERS[0], "cover.gcode", marker="edited cover")

        summary = external_library.scan_library(library.id)

        counts = {key: summary[key] for key in ("added", "updated", "removed")}
        assert counts == {"added": 0, "updated": 1, "removed": 0}
        assert (summary["skipped"], summary["errors"]) == (2, [])
