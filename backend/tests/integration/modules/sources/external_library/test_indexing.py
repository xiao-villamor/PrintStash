"""Bytes the catalog already knows join their Model without moving it.

A Model somebody filed keeps its Collection. One that has none is filed where the
scan found its file, so it does not stay lost outside every folder.
"""

from sqlmodel import Session

from app.db.models import Collection
from app.modules.sources.external_library.indexing import model_for
from tests.factories import build_collection

KNOWN = "a" * 64


def _found(session: Session, home: Collection | None):
    return model_for(session, blob_hash=KNOWN, name="Bracket", home=lambda: home)


class TestModelFor:
    def test_files_a_known_model_without_a_collection(
        self, db_session: Session
    ) -> None:
        model = _found(db_session, None)
        home = build_collection(db_session, "NAS")

        found = _found(db_session, home)

        assert (found.id, found.collection_id) == (model.id, home.id)

    def test_leaves_it_unfiled_when_the_scan_has_no_home(
        self, db_session: Session
    ) -> None:
        model = _found(db_session, None)

        found = _found(db_session, None)

        assert (found.id, found.collection_id) == (model.id, None)

    def test_a_filed_model_stays_where_it_is(self, db_session: Session) -> None:
        chosen = build_collection(db_session, "Chosen")
        model = _found(db_session, chosen)

        found = _found(db_session, build_collection(db_session, "NAS"))

        assert (found.id, found.collection_id) == (model.id, chosen.id)
