"""A Telegram button that makes no sense is refused by the database."""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.db.models import (
    TelegramAction,
    TelegramOutcome,
    TelegramPeriod,
    TelegramTopic,
    TelegramView,
)
from tests.factories import build_telegram_button

STATISTICS = TelegramAction.SHOW_STATISTICS
HISTORY = TelegramAction.SHOW_HISTORY
WEEK = TelegramPeriod.WEEK
COSTS = TelegramTopic.COSTS


class TestTelegramButton:
    @pytest.mark.parametrize(
        "fields",
        [
            {"action": STATISTICS, "topic": COSTS, "period": WEEK},
            {"action": HISTORY, "page": 0},
            {"action": TelegramAction.REPRINT, "view": TelegramView.PRINT, "page": 2},
        ],
        ids=["statistics", "history", "print"],
    )
    def test_keeps_one_that_says_where_it_leads(
        self, db_session: Session, fields: dict[str, object]
    ) -> None:
        assert build_telegram_button(db_session, **fields).token

    @pytest.mark.parametrize(
        "fields",
        [
            {"action": STATISTICS},
            {"action": STATISTICS, "topic": COSTS},
            {"topic": COSTS, "period": WEEK},
            {"action": HISTORY},
            {"action": HISTORY, "page": -1},
            {"page": 0},
            {"action": TelegramAction.REPRINT, "view": TelegramView.PRINT},
            {"outcome": TelegramOutcome.DONE},
            {"view": TelegramView.NOTICE},
        ],
        ids=[
            "no-topic",
            "no-period",
            "topic-of-nothing",
            "no-page",
            "negative-page",
            "page-of-nothing",
            "print-without-page",
            "outcome-unused",
            "notice-without-delivery",
        ],
    )
    def test_refuses_one_that_contradicts_itself(
        self, db_session: Session, fields: dict[str, object]
    ) -> None:
        with pytest.raises(IntegrityError):
            build_telegram_button(db_session, **fields)
