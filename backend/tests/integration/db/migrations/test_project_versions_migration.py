"""Editable project lineage can be added without rebuilding existing files."""

from pathlib import Path

from alembic.config import Config
from sqlmodel import Session, create_engine, select

from alembic import command
from app.db.models import File, ProjectVersion
from tests.factories.library import build_file, build_model
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PREVIOUS = "7f8d53b8fac0"
REVISION = "9be91634d204"


def test_upgrades_existing_project_artifacts(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'project-versions.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, PREVIOUS)

    engine = create_engine(url)
    try:
        with Session(engine) as session:
            model = build_model(session)
            original = build_file(session, model, filename="original.3mf")
            working = build_file(session, model, filename="working.3mf")
            original_id, working_id = original.id, working.id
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
    finally:
        engine.dispose()
