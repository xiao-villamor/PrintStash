"""The navigation asks for the open count, so everybody pays for that read.

An account that never shared a Collection must not wait for the links and requests
of those who did: both tables are entered through an index, in a fixed number of
statements.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.db.models import Collection, Model, User
from app.modules.sharing import request_desk
from app.schemas.sharing import PrintRequestSummary
from tests._statements import StatementLog


@pytest.fixture
def requested(
    make_user,
    make_collection,
    make_model,
    make_collection_share_link,
    make_print_request,
) -> None:
    """Another member's link with a request."""
    shelf: Collection = make_collection("Workshop")
    model: Model = make_model("Hook", collection_id=shelf.id)
    link = make_collection_share_link(shelf, make_user("sharer"), allow_requests=True)
    make_print_request(link, model)


class TestSummary:
    @pytest.mark.parametrize("superuser", [False, True], ids=["member", "superuser"])
    def test_reads_links_and_requests_through_an_index(
        self,
        db_session: Session,
        sql_statements: StatementLog,
        make_user,
        requested: None,
        superuser: bool,
    ) -> None:
        user: User = make_user("reader", superuser=superuser)
        with sql_statements.recording():
            answer = request_desk.summary(db_session, user)

        assert answer == PrintRequestSummary(visible=superuser, open=int(superuser))
        plans = [
            row[-1]
            for statement in sql_statements.statements
            for row in db_session.connection().exec_driver_sql(
                f"EXPLAIN QUERY PLAN {statement.sql}",
                tuple(None for _ in range(statement.sql.count("?"))),
            )
        ]
        assert sql_statements.count <= 2
        assert any("ix_share_links_requests_owner" in step for step in plans), plans
        assert not any(
            step.startswith(("SCAN print_requests", "SCAN share_links"))
            and "INDEX" not in step
            for step in plans
        ), plans
