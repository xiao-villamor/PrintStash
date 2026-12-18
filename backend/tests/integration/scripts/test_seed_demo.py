"""The demo seeder fills a library the current schema accepts.

It writes rows through the ORM, so a schema rule it does not follow (every
Artifact belongs to a Design Version) breaks it only when someone runs it.
"""

from __future__ import annotations

from sqlmodel import Session, select

from app.db.models import DesignVersion, File, Model
from scripts.seed_demo import MODELS, seed, wipe


def _demo_models(session: Session) -> list[Model]:
    names = [name for name, _, _ in MODELS]
    return list(session.exec(select(Model).where(Model.name.in_(names))).all())  # pyright: ignore[reportAttributeAccessIssue]


class TestSeed:
    def test_each_demo_model_shows_its_files_in_an_active_first_version(
        self, db_session: Session
    ) -> None:
        seed(db_session)

        models = _demo_models(db_session)
        assert len(models) == len(MODELS)
        for model in models:
            versions = db_session.exec(
                select(DesignVersion).where(DesignVersion.model_id == model.id)
            ).all()
            files = db_session.exec(select(File).where(File.model_id == model.id)).all()
            assert [v.number for v in versions] == [1]
            assert model.active_design_version_id == versions[0].id
            assert {f.design_version_id for f in files} == {versions[0].id}


class TestWipe:
    def test_removes_the_demo_models_with_their_history(
        self, db_session: Session
    ) -> None:
        seed(db_session)
        ids = [m.id for m in _demo_models(db_session)]

        wipe(db_session)

        assert _demo_models(db_session) == []
        assert (
            db_session.exec(
                select(DesignVersion).where(DesignVersion.model_id.in_(ids))  # pyright: ignore[reportAttributeAccessIssue]
            ).all()
            == []
        )
