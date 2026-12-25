"""The Library card indexes upgrade a used vault without touching its cards."""

import pytest
from sqlalchemy import inspect
from sqlmodel import Session, create_engine, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import Model, MultipartModel
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories import build_collection, build_model, build_multipart_model

_BEFORE = "ca99aa40df4c"
_BY_DATE = ["deleted_at", "updated_at", "id", "collection_id"]
_BY_FOLDER = ["deleted_at", "collection_id", "updated_at", "id"]


def _card_indexes(engine) -> dict[str, list]:
    return {
        index["name"]: index["column_names"]
        for table in ("models", "multipart_models")
        for index in inspect(engine).get_indexes(table)
        if "deleted_updated_id" in index["name"]
        or "deleted_collection" in index["name"]
    }


class TestLibraryCardIndexUpgrade:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_round_trip_keeps_every_card(self, tmp_path, postgres):
        url = (
            fresh_postgres_database("library_card_indexes")
            if postgres
            else f"sqlite:///{tmp_path / 'vault.db'}"
        )
        run_migrations(url)
        config = _alembic_config(url)
        engine = create_engine(normalize_database_url(url))
        columns = [
            (table.id, table.collection_id, table.updated_at, table.deleted_at)
            for table in (Model, MultipartModel)
        ]
        try:
            with Session(engine) as session:
                folder = build_collection(session, "Parts")
                build_model(session, collection=folder)
                build_model(session, trashed=True)
                build_multipart_model(session, collection=folder)
                expected = [session.exec(select(*card)).all() for card in columns]

            for revision in (_BEFORE, "head", _BEFORE, "head"):
                if revision == "head":
                    command.upgrade(config, "head")
                    indexes = {
                        "ix_models_deleted_updated_id_collection": _BY_DATE,
                        "ix_models_deleted_collection_updated_id": _BY_FOLDER,
                        "ix_multipart_models_deleted_updated_id_collection": _BY_DATE,
                    }
                else:
                    command.downgrade(config, _BEFORE)
                    indexes = {
                        "ix_models_deleted_updated_id": [
                            "deleted_at",
                            "updated_at",
                            "id",
                        ]
                    }
                assert _card_indexes(engine) == indexes
                with Session(engine) as session:
                    assert [
                        session.exec(select(*card)).all() for card in columns
                    ] == expected
        finally:
            engine.dispose()
