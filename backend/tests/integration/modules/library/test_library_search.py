"""Library text and effective-tag filters compose without narrowing absent filters."""

import pytest
from sqlmodel import select

from app.db.models import Model
from app.db.scopes import live
from app.modules.library.library_search import apply_library_search


class TestApplyLibrarySearch:
    @pytest.mark.parametrize("tag_slugs", [[], ["", "  "]], ids=["absent", "blank"])
    def test_preserves_models_without_an_effective_tag_filter(
        self, db_session, make_model, make_tag, tag_model, tag_slugs
    ):
        tagged = make_model("Tagged")
        plain = make_model("Plain")
        tag_model(tagged, make_tag("hardware"))

        statement = apply_library_search(
            select(Model).where(live(Model), Model.id.in_([tagged.id, plain.id])),
            query=None,
            tag_slugs=tag_slugs,
        )
        rows = db_session.exec(statement).all()

        assert {row.id for row in rows} == {tagged.id, plain.id}

    def test_intersects_text_with_effective_tags(
        self, db_session, make_model, make_tag, tag_model
    ):
        bracket = make_model("Router bracket")
        make_model("Router stand")
        adapter = make_model("Cable adapter")
        hardware = make_tag("hardware")
        tag_model(bracket, hardware)
        tag_model(adapter, hardware)

        statement = apply_library_search(
            select(Model).where(live(Model)),
            query="router",
            tag_slugs=["hardware"],
        )

        assert [row.id for row in db_session.exec(statement).all()] == [bracket.id]

    @pytest.mark.parametrize("field", ["model", "artifact", "collection", "tag"])
    def test_ignores_case_outside_ascii(
        self,
        db_session,
        make_model,
        make_file,
        make_collection,
        make_tag,
        tag_model,
        field,
    ):
        if field == "model":
            found = make_model("Кронштейн")
        elif field == "artifact":
            found = make_model("First")
            make_file(found, filename="Кронштейн.stl")
        elif field == "collection":
            found = make_model("First", collection=make_collection("Кронштейн"))
        else:
            found = make_model("First")
            tag_model(found, make_tag("Кронштейн"))
        make_model("Крышка")

        statement = apply_library_search(
            select(Model).where(live(Model)), query=" кронштейн ", tag_slugs=[]
        )

        assert [row.id for row in db_session.exec(statement).all()] == [found.id]

    def test_matches_an_underscore_literally_in_artifact_names(
        self, db_session, make_model, make_file
    ):
        bracket = make_model("Bracket")
        make_file(bracket, filename="mount_left.stl")
        make_file(make_model("Adapter"), filename="mountXleft.stl")

        statement = apply_library_search(
            select(Model).where(live(Model)), query="mount_left", tag_slugs=[]
        )

        assert [row.id for row in db_session.exec(statement).all()] == [bracket.id]
