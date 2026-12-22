"""The Inbox attention read bypasses later terminal captures."""

from datetime import timedelta

import pytest
from sqlalchemy import insert

from app.core.time import utcnow
from app.db.models import InboxItem, InboxItemState
from app.modules.ingestion.inbox.views import list_attention
from tests.factories import build_inbox_item, build_user
from tests.fakes.sqlite_work import sqlite_work


class TestInboxAttention:
    @pytest.mark.parametrize("admin", [False, True])
    def test_attention_work_is_independent_of_completed_history(
        self, db_session, admin
    ):
        owner = build_user(db_session, superuser=admin)
        other = build_user(db_session)
        other_ids = [other.id, *(build_user(db_session).id for _ in range(4))]
        now = utcnow()
        pending = build_inbox_item(
            db_session, owner, state=InboxItemState.REVIEW, updated_at=now
        )
        other_pending = build_inbox_item(
            db_session, other, state=InboxItemState.FAILED, updated_at=now
        )
        complete = build_inbox_item(
            db_session, owner, state=InboxItemState.COMPLETED, updated_at=now
        )
        template = complete.model_dump(exclude={"id"})
        previous = 0
        instructions = []
        for size in (1_000, 10_000):
            db_session.execute(
                insert(InboxItem),
                [
                    {
                        **template,
                        "owner_user_id": (
                            owner.id
                            if index % 2 == 0
                            else other_ids[index % len(other_ids)]
                        ),
                        "updated_at": now + timedelta(seconds=index),
                    }
                    for index in range(previous, size)
                ],
            )
            db_session.commit()
            db_session.connection().exec_driver_sql("ANALYZE")

            with sqlite_work(db_session) as work:
                items = list_attention(db_session, owner)
            instructions.append(work.instructions)
            assert [item.id for item in items] == (
                [other_pending.id, pending.id] if admin else [pending.id]
            )
            previous = size

        assert instructions[1] <= instructions[0] + 500, instructions
