"""Editable project lineage can be added without rebuilding existing files."""

from datetime import datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import MetaData, Table
from sqlmodel import Session, create_engine, select

from alembic import command
from app.db.models import File, ProjectVersion
from tests.factories.library import build_model
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PREVIOUS = "7f8d53b8fac0"
REVISION = "9be91634d204"


@pytest.mark.parametrize(
    "previous", [PREVIOUS, "be5cd8cdd20b"], ids=["original-base", "upstream-main"]
)
def test_upgrades_existing_project_artifacts(tmp_path: Path, previous: str) -> None:
    url = f"sqlite:///{tmp_path / 'project-versions.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, previous)

    engine = create_engine(url)
    try:
        with Session(engine) as session:
            model = build_model(session)
            # Seed the historical schema, independently of columns added to
            # today's File model after this migration's predecessor.
            files = Table("files", MetaData(), autoload_with=engine)
            ids = []
            for version, filename in enumerate(
                ("original.3mf", "working.3mf"), start=1
            ):
                result = session.execute(
                    files.insert().values(
                        model_id=model.id,
                        path=filename,
                        original_filename=filename,
                        file_type="THREE_MF",
                        version=version,
                        size_bytes=1,
                        sha256="a" * 64,
                        is_recommended=False,
                        is_external=False,
                        uploaded_at=datetime(2026, 1, 1),
                    )
                )
                ids.append(result.inserted_primary_key[0])
            original_id, working_id = ids
            session.commit()
        assert original_id is not None and working_id is not None

        command.upgrade(config, REVISION)

        with Session(engine) as session:
            assert session.exec(select(ProjectVersion)).all() == []
            session.add(ProjectVersion(file_id=working_id, source_id=original_id))
            session.commit()
            assert session.exec(select(ProjectVersion.source_id)).one() == original_id
            assert session.exec(
                select(File.original_filename).order_by(File.id)
            ).all() == ["original.3mf", "working.3mf"]
        command.upgrade(config, "head")
        with Session(engine) as session:
            assert session.exec(select(ProjectVersion.source_id)).one() == original_id
            assert session.exec(
                select(File.original_filename).order_by(File.id)
            ).all() == ["original.3mf", "working.3mf"]
    finally:
        engine.dispose()
