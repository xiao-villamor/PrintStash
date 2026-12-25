"""A document request that races its own repeat still makes one document."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db.models import Document, User
from app.db.session import get_session_factory
from app.modules.library import document_creation
from app.schemas.documents import DocumentCreate
from tests.factories import build_user

REQUEST = UUID(int=1)


@pytest.fixture
def author(db_session: Session) -> User:
    return build_user(db_session, "guide-author", superuser=True)


class TestCreateMarkdown:
    def test_a_request_racing_itself_creates_one_document(
        self, db_session: Session, author: User
    ) -> None:
        """The repeat commits after the first one looked and before it writes."""
        payload = DocumentCreate(name="Guide", body="Oil the parts")
        author_id = author.id
        winners: list[int | None] = []

        def repeat_first(*_args: object) -> None:
            with get_session_factory().session() as other:
                winner = document_creation.create_markdown(
                    other,
                    other.get_one(User, author_id),
                    payload,
                    collection_id=None,
                    request_id=REQUEST,
                )
                winners.append(winner.id)

        event.listen(db_session, "before_flush", repeat_first, once=True)

        created = document_creation.create_markdown(
            db_session, author, payload, collection_id=None, request_id=REQUEST
        )

        assert winners == [created.id]
        assert len(db_session.exec(select(Document)).all()) == 1

    def test_reports_a_collision_that_is_no_repeat(
        self, db_session: Session, author: User
    ) -> None:
        payload = DocumentCreate(name="Guide")

        with pytest.raises(IntegrityError):
            document_creation.create_markdown(
                db_session, author, payload, collection_id=999_999, request_id=REQUEST
            )

        assert db_session.exec(select(Document)).all() == []
