"""Notification event names keep every legacy delivery while admitting insights."""

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import NotificationDelivery, NotificationEventType
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.ops import build_notification_channel
from tests.factories.printers import build_notification_delivery

_PREVIOUS = "67daeb9a44f5"


class TestNotificationEventNames:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
    )
    def test_round_trip_preserves_legacy_deliveries(self, dialect, tmp_path):
        url = (
            f"sqlite:///{tmp_path / 'vault.db'}"
            if dialect == "sqlite"
            else fresh_postgres_database("notification_events")
        )
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                channel = build_notification_channel(session)
                channel_id = channel.id
                previous = build_notification_delivery(
                    session, channel, event_type=NotificationEventType.STORAGE_RECOVERY
                ).id
                new = build_notification_delivery(
                    session, channel, event_type=NotificationEventType.ANALYTICS_INSIGHT
                ).id
            command.downgrade(_alembic_config(url), _PREVIOUS)
            with engine.connect() as conn:
                assert conn.execute(
                    text("SELECT id, event_type FROM notification_deliveries")
                ).all() == [(previous, "STORAGE_RECOVERY")]
            run_migrations(url)
            with Session(engine) as session:
                assert (
                    session.get_one(NotificationDelivery, previous).event_type
                    is NotificationEventType.STORAGE_RECOVERY
                )
                assert session.get(NotificationDelivery, new) is None
                created = build_notification_delivery(
                    session,
                    session.get_one(type(channel), channel_id),
                    event_type=NotificationEventType.ANALYTICS_INSIGHT,
                )
                assert created.event_type is NotificationEventType.ANALYTICS_INSIGHT
        finally:
            engine.dispose()
