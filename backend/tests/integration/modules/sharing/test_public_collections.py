"""Listing a large shared Collection costs what a small one costs.

A visitor's page is anonymous traffic, so its work must not follow the size of the
library: the same statements and parameters at 30 and 5,000 Models, the Models of
the link found through their Collection index, and only one page of rows built.
"""

from __future__ import annotations

import pytest
from sqlalchemy import insert
from sqlmodel import Session

from app.db.models import Collection, Model, ShareLink, User
from app.modules.sharing import public_collections
from app.schemas.sharing import SharedModelPage
from tests._statements import StatementLog

TOKEN = "collection-link-token"


@pytest.fixture
def creator(make_user, grant_role, shelf: Collection) -> User:
    user = make_user("creator")
    grant_role(user, shelf)
    return user


@pytest.fixture
def shelf(make_collection) -> Collection:
    return make_collection("Workshop")


@pytest.fixture
def link(make_collection_share_link, shelf: Collection, creator: User) -> ShareLink:
    return make_collection_share_link(
        shelf, creator, token=TOKEN, include_descendants=True
    )


def _fill(session: Session, collection: Collection, first: int, last: int) -> None:
    session.exec(
        insert(Model),
        params=[
            {
                "name": f"Part {index:05}",
                "slug": f"part-{index}",
                "hash": f"{index:064}",
                "collection_id": collection.id,
            }
            for index in range(first, last)
        ],
    )
    session.commit()


def _open_page(session: Session, search: str | None = None) -> SharedModelPage:
    shared = public_collections.resolve(session, TOKEN)
    return public_collections.list_models(
        session, shared, search=search, cursor=None, limit=24
    )


class TestListModels:
    @pytest.mark.parametrize("search", [None, "part"])
    def test_does_the_same_work_for_five_thousand_models(
        self,
        db_session: Session,
        sql_statements: StatementLog,
        link: ShareLink,
        shelf: Collection,
        search: str | None,
    ) -> None:
        _fill(db_session, shelf, 0, 30)
        with sql_statements.recording():
            _open_page(db_session, search)
        small = (sql_statements.count, sql_statements.max_bound_parameters)
        db_session.expire_all()

        _fill(db_session, shelf, 30, 5000)
        with sql_statements.recording():
            page = _open_page(db_session, search)

        assert (sql_statements.count, sql_statements.max_bound_parameters) == small
        assert len(page.items) == 24
        assert page.next_cursor is not None

    def test_finds_the_models_by_their_collection(
        self,
        db_session: Session,
        sql_statements: StatementLog,
        link: ShareLink,
        shelf: Collection,
    ) -> None:
        _fill(db_session, shelf, 0, 30)
        with sql_statements.recording():
            _open_page(db_session)
        listing = sql_statements.statements[-1].sql
        parameters = tuple(None for _ in range(listing.count("?")))

        plan = db_session.connection().exec_driver_sql(
            f"EXPLAIN QUERY PLAN {listing}", parameters
        )

        steps = [row[-1] for row in plan]
        assert any(
            "SEARCH models USING INDEX" in step and "collection_id=?" in step
            for step in steps
        ), steps
        assert not any(step.startswith("SCAN models") for step in steps), steps
