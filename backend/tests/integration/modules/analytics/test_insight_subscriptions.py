"""Each administrator opts channels in or out of insight notifications."""

import pytest

from app.core.errors import OperationError
from app.db.models import InsightKind
from app.modules.analytics.insight_subscriptions import (
    set_insight_subscription,
    subscriptions_for_channel,
)
from tests.factories import build_notification_channel


class TestInsightSubscriptions:
    def test_lists_the_enabled_kinds_in_order(self, db_session, make_user):
        actor = make_user(superuser=True)
        channel = build_notification_channel(db_session)
        for kind in (InsightKind.SPOOL_SHORTAGE, InsightKind.DURATION_DRIFT):
            set_insight_subscription(db_session, actor, channel.id, kind, True)

        kinds = subscriptions_for_channel(db_session, actor, channel.id)

        assert isinstance(kinds, list)
        first, second = kinds
        assert first is InsightKind.DURATION_DRIFT
        assert second is InsightKind.SPOOL_SHORTAGE

    def test_keeps_one_row_for_a_repeated_opt_in(self, db_session, make_user):
        actor = make_user(superuser=True)
        channel = build_notification_channel(db_session)
        for _ in range(2):
            set_insight_subscription(
                db_session, actor, channel.id, InsightKind.MODEL_FAILURE, True
            )

        assert subscriptions_for_channel(db_session, actor, channel.id) == [
            InsightKind.MODEL_FAILURE
        ]

    def test_opting_out_removes_the_kind(self, db_session, make_user):
        actor = make_user(superuser=True)
        channel = build_notification_channel(db_session)
        set_insight_subscription(
            db_session, actor, channel.id, InsightKind.COST_DRIFT, True
        )

        set_insight_subscription(
            db_session, actor, channel.id, InsightKind.COST_DRIFT, False
        )

        assert subscriptions_for_channel(db_session, actor, channel.id) == []

    def test_keeps_other_administrators_subscriptions_apart(
        self, db_session, make_user
    ):
        channel = build_notification_channel(db_session)
        owner, other = make_user(superuser=True), make_user(superuser=True)
        set_insight_subscription(
            db_session, owner, channel.id, InsightKind.FILAMENT_WASTE, True
        )

        assert subscriptions_for_channel(db_session, other, channel.id) == []

    def test_rejects_queue_risk(self, db_session, make_user):
        channel = build_notification_channel(db_session)

        with pytest.raises(OperationError, match="insight_subscription_invalid"):
            set_insight_subscription(
                db_session,
                make_user(superuser=True),
                channel.id,
                InsightKind.QUEUE_RISK,
                True,
            )

    def test_rejects_an_unknown_channel(self, db_session, make_user):
        with pytest.raises(OperationError, match="notification_channel_not_found"):
            set_insight_subscription(
                db_session,
                make_user(superuser=True),
                999_999,
                InsightKind.COST_DRIFT,
                True,
            )
