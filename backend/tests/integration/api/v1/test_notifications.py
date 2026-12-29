"""Notification channels: secrets in, masks out, and nothing undeliverable stored.

A channel holds the credential that reaches an operator — a Discord webhook URL, a
Telegram bot token. Two rules protect it. Reads mask the value and expose a
`has_<key>` flag instead, so the settings page can say "configured" without handing the
secret to anyone who can open it. And an update *preserves* what is stored when the
field is absent or comes back as the mask, because the UI re-sends what it rendered: a
mask written back verbatim would replace a working webhook with the literal `********`.

The other rule is that a channel is validated when it is saved, not when it is used.
Every target has required config and its URL fields must be http(s), so a channel that
could never deliver is refused at the API rather than discovered at 3am when a print
fails and nothing is sent.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from app.core.url_safety import PinnedTarget
from app.db.models import (
    LibraryRevision,
    NotificationChannel,
    NotificationDelivery,
    NotificationTarget,
    PrinterRole,
    TelegramBot,
    TelegramChat,
)
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.notifications.notifications import _REQUIRED_CONFIG_FIELDS
from tests.integration.conftest import UserHeaders

MASK = "********"
WEBHOOK_URL = "https://hooks.example.test/vault"
MAX_NAME = 128

# One valid config per target, derived from the same registry the API validates against.
TARGET_CONFIG: dict[NotificationTarget, dict[str, str]] = {
    NotificationTarget.WEBHOOK: {"url": WEBHOOK_URL},
    NotificationTarget.DISCORD: {
        "url": "https://discord.example.test/api/webhooks/1/x"
    },
    NotificationTarget.TELEGRAM: {"bot_token": "bot-token", "chat_id": "123456"},
    NotificationTarget.NTFY: {"topic": "printstash"},
    NotificationTarget.BARK: {"device_key": "device-key"},
    NotificationTarget.WECOM: {"url": "https://wecom.example.test/send?key=robot-key"},
    NotificationTarget.FEISHU: {
        "url": "https://feishu.example.test/hook/robot-key",
        "secret": "robot-secret",
    },
    NotificationTarget.DINGTALK: {
        "url": "https://dingtalk.example.test/send?access_token=robot-key",
        "secret": "robot-secret",
    },
}


def _create(client: TestClient, headers: dict[str, str], **overrides: Any):
    body: dict[str, Any] = {
        "name": "My webhook",
        "target": "webhook",
        "config": {"url": WEBHOOK_URL},
        "events": ["print_completed", "print_failed"],
    }
    body.update(overrides)
    return client.post("/api/v1/notifications/channels", json=body, headers=headers)


@pytest.fixture
def channel_id(client: TestClient, auth_headers: dict[str, str]) -> int:
    return _create(client, auth_headers).json()["id"]


@pytest.fixture
def delivery_target():
    """Stand in for the outbound webhook, recording the URL it was sent to."""
    response = MagicMock(status_code=204, text="")
    transport = MagicMock(request=AsyncMock(return_value=response))
    transport.__aenter__ = AsyncMock(return_value=transport)
    transport.__aexit__ = AsyncMock(return_value=False)
    pinned = PinnedTarget(
        url=WEBHOOK_URL, host="hooks.example.test", port=443, ip="93.184.216.34"
    )

    def send(client: TestClient, headers: dict[str, str], channel: int) -> str:
        with (
            patch(
                "app.modules.notifications.notifications._client_for",
                return_value=transport,
            ),
            patch(
                "app.modules.notifications.notifications.resolve_public_target",
                return_value=pinned,
            ),
        ):
            result = client.post(
                f"/api/v1/notifications/channels/{channel}/test", headers=headers
            )
        assert result.status_code == 200, result.text
        assert result.json()["ok"] is True
        return transport.request.call_args.args[1]

    return send


class TestGetSettings:
    def test_reports_the_master_switch(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = client.get("/api/v1/notifications", headers=auth_headers).json()

        assert body["enabled"] is False

    def test_lists_the_channels_alongside_it(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        body = client.get("/api/v1/notifications", headers=auth_headers).json()

        assert [row["id"] for row in body["channels"]] == [channel_id]

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/notifications").status_code == 401

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.get("/api/v1/notifications", headers=user_headers("operator"))

        assert response.status_code == 403, response.text


class TestUpdateSettings:
    def test_enables_notifications(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.put(
            "/api/v1/notifications", json={"enabled": True}, headers=auth_headers
        )

        body = client.get("/api/v1/notifications", headers=auth_headers).json()
        assert body["enabled"] is True

    def test_disables_notifications(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.put(
            "/api/v1/notifications", json={"enabled": True}, headers=auth_headers
        )

        client.put(
            "/api/v1/notifications", json={"enabled": False}, headers=auth_headers
        )

        body = client.get("/api/v1/notifications", headers=auth_headers).json()
        assert body["enabled"] is False

    def test_rejects_an_unknown_field(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.put(
            "/api/v1/notifications",
            json={"enabled": True, "unexpected": 1},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.put(
            "/api/v1/notifications",
            json={"enabled": True},
            headers=user_headers("operator"),
        )

        assert response.status_code == 403, response.text


class TestListChannels:
    def test_lists_the_stored_channels(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        listed = client.get(
            "/api/v1/notifications/channels", headers=auth_headers
        ).json()

        assert [row["id"] for row in listed] == [channel_id]

    def test_returns_an_empty_list_with_no_channels(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert (
            client.get("/api/v1/notifications/channels", headers=auth_headers).json()
            == []
        )

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.get(
            "/api/v1/notifications/channels", headers=user_headers("operator")
        )

        assert response.status_code == 403, response.text


class TestCreateChannel:
    def test_returns_the_created_channel(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = _create(client, auth_headers)

        assert response.status_code == 201, response.text
        assert response.json()["name"] == "My webhook"

    def test_masks_a_secret_in_the_response(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(client, auth_headers).json()

        assert body["config"]["url"] == MASK
        assert WEBHOOK_URL not in str(body)

    @pytest.mark.parametrize(
        ("target", "secrets"),
        [
            (NotificationTarget.BARK, {"device_key"}),
            (NotificationTarget.WECOM, {"url"}),
            (NotificationTarget.FEISHU, {"url", "secret"}),
            (NotificationTarget.DINGTALK, {"url", "secret"}),
        ],
        ids=lambda value: getattr(value, "value", ""),
    )
    def test_never_returns_what_lets_someone_post_to_a_group(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        target: NotificationTarget,
        secrets: set[str],
    ) -> None:
        body = _create(
            client, auth_headers, target=target.value, config=TARGET_CONFIG[target]
        ).json()

        assert body["config"] == dict.fromkeys(secrets, MASK)
        stored = (
            db_session.connection()
            .execute(text("SELECT config_json FROM notification_channels"))
            .scalar_one()
        )
        assert {
            value for value in TARGET_CONFIG[target].values() if value in stored
        } == set()

    def test_reports_secret_presence_as_a_flag(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(client, auth_headers).json()

        assert body["config_flags"]["has_url"] is True

    def test_returns_non_secret_config_as_is(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(
            client, auth_headers, target="ntfy", config={"topic": "printstash"}
        ).json()

        assert body["config"]["topic"] == "printstash", (
            "a topic is not a credential and stays readable"
        )

    def test_keeps_the_events_it_was_given(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(client, auth_headers).json()

        assert set(body["events"]) == {"print_completed", "print_failed"}

    def test_drops_every_event_it_cannot_use(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(
            client,
            auth_headers,
            events=["print_completed", "bogus", "print_completed"],
        ).json()

        assert body["events"] == ["print_completed"]

    def test_rejects_an_empty_event_list(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert _create(client, auth_headers, events=[]).status_code == 400

    @pytest.mark.parametrize(
        ("target", "missing"),
        [
            pytest.param(target, field, id=f"{target.value}-without-{field}")
            for target, fields in _REQUIRED_CONFIG_FIELDS.items()
            for field in fields
        ],
    )
    def test_requires_every_field_its_target_needs(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        target: NotificationTarget,
        missing: str,
    ) -> None:
        config = {k: v for k, v in TARGET_CONFIG[target].items() if k != missing}

        response = _create(client, auth_headers, target=target.value, config=config)

        assert response.status_code == 400, response.text
        assert missing in response.json()["detail"]

    @pytest.mark.parametrize(
        ("target", "config"),
        [
            (NotificationTarget.BARK, {"device_key": "k", "server_url": "ftp://b"}),
            (NotificationTarget.WECOM, {"url": "ftp://b"}),
            (NotificationTarget.FEISHU, {"url": "ftp://b"}),
            (NotificationTarget.DINGTALK, {"url": "ftp://b"}),
        ],
        ids=lambda value: getattr(value, "value", ""),
    )
    def test_rejects_an_address_that_is_not_http_for_every_group_robot(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        target: NotificationTarget,
        config: dict[str, str],
    ) -> None:
        response = _create(client, auth_headers, target=target.value, config=config)

        assert response.status_code == 400, response.text

    def test_rejects_a_config_url_that_is_not_http(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = _create(
            client, auth_headers, config={"url": "ftp://example.test/hook"}
        )

        assert response.status_code == 400, response.text

    @pytest.mark.parametrize("target", list(NotificationTarget), ids=lambda t: t.value)
    def test_accepts_every_target_with_its_required_config(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        target: NotificationTarget,
    ) -> None:
        response = _create(
            client,
            auth_headers,
            name=f"{target.value} channel",
            target=target.value,
            config=TARGET_CONFIG[target],
        )

        assert response.status_code == 201, response.text

    def test_rejects_an_unknown_target(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = _create(client, auth_headers, target="carrier-pigeon")

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("", id="empty"),
            pytest.param("x" * (MAX_NAME + 1), id="over-max"),
        ],
    )
    def test_rejects_a_name_outside_the_length_bounds(
        self, client: TestClient, auth_headers: dict[str, str], name: str
    ) -> None:
        assert _create(client, auth_headers, name=name).status_code == 422

    def test_rejects_an_unknown_field(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert _create(client, auth_headers, unexpected="ignored").status_code == 422

    def test_enables_a_new_channel_by_default(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = _create(client, auth_headers).json()

        assert body["enabled"] is True

    def test_sends_photos_on_a_new_channel_by_default(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert _create(client, auth_headers).json()["include_photo"] is True

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(client, user_headers("operator"))

        assert response.status_code == 403, response.text


class TestUpdateChannel:
    @pytest.mark.parametrize(
        ("target", "config", "secret"),
        [
            (NotificationTarget.BARK, {"device_key": "k"}, "device_key"),
            (NotificationTarget.NTFY, {"topic": "prints", "token": "t"}, "token"),
        ],
        ids=lambda value: getattr(value, "value", ""),
    )
    @pytest.mark.parametrize(
        ("typed", "status"),
        [pytest.param("", 400, id="kept"), pytest.param("new", 200, id="typed-again")],
    )
    def test_never_sends_a_kept_key_to_another_server(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        target: NotificationTarget,
        config: dict[str, str],
        secret: str,
        typed: str,
        status: int,
    ) -> None:
        channel = _create(
            client, auth_headers, target=target.value, config=config
        ).json()

        response = client.patch(
            f"/api/v1/notifications/channels/{channel['id']}",
            headers=auth_headers,
            json={"config": {"server_url": "https://elsewhere.test", secret: typed}},
        )

        assert response.status_code == status, response.text

    def test_stops_sending_photos(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        response = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            headers=auth_headers,
            json={"include_photo": False},
        )

        assert response.json()["include_photo"] is False

    def test_photo_choice_advances_the_edit_version(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        channel = _create(client, auth_headers, include_photo=True).json()

        response = client.patch(
            f"/api/v1/notifications/channels/{channel['id']}",
            headers=auth_headers,
            json={"include_photo": False},
        )

        assert response.json()["edit_version"] == channel["edit_version"] + 1

    def test_another_edit_keeps_the_photo_choice(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        channel = _create(client, auth_headers, include_photo=False).json()

        response = client.patch(
            f"/api/v1/notifications/channels/{channel['id']}",
            headers=auth_headers,
            json={"name": "Renamed"},
        )

        assert response.json()["include_photo"] is False

    def test_renames_the_channel(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        response = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["name"] == "Renamed"

    def test_keeps_the_stored_secret_when_it_is_not_sent(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        channel_id: int,
        delivery_target,
    ) -> None:
        client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )

        assert delivery_target(client, auth_headers, channel_id) == WEBHOOK_URL

    def test_keeps_the_stored_secret_when_the_mask_is_sent_back(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        channel_id: int,
        delivery_target,
    ) -> None:
        client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"config": {"url": MASK}},
            headers=auth_headers,
        )

        assert delivery_target(client, auth_headers, channel_id) == WEBHOOK_URL, (
            "the UI re-sends what it rendered; the mask must not overwrite the secret"
        )

    def test_replaces_the_event_list(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        body = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"events": ["printer_offline"]},
            headers=auth_headers,
        ).json()

        assert body["events"] == ["printer_offline"]

    def test_sets_the_printer_scope(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        body = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"printer_ids": [3, 4]},
            headers=auth_headers,
        ).json()

        assert body["printer_ids"] == [3, 4]

    def test_clears_the_printer_scope_when_sent_null(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"printer_ids": [3, 4]},
            headers=auth_headers,
        )

        body = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"printer_ids": None},
            headers=auth_headers,
        ).json()

        assert body["printer_ids"] is None, "an explicit null means every printer again"

    def test_resets_the_failure_count_when_re_enabled(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        channel_id: int,
    ) -> None:
        channel = db_session.get(NotificationChannel, channel_id)
        assert channel is not None
        channel.enabled = False
        channel.consecutive_failures = 10
        db_session.add(channel)
        db_session.commit()

        body = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"enabled": True},
            headers=auth_headers,
        ).json()

        assert body["enabled"] is True
        # Without the reset it would trip its own auto-disable on the next failure.
        assert body["consecutive_failures"] == 0

    def test_keeps_the_stored_secret_when_it_is_sent_blank(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        channel_id: int,
        delivery_target,
    ) -> None:
        client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"config": {"url": ""}},
            headers=auth_headers,
        )

        assert delivery_target(client, auth_headers, channel_id) == WEBHOOK_URL, (
            "a blank secret means 'unchanged', the same as the mask"
        )

    def test_rejects_a_config_that_would_not_deliver(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        # `topic` is not a secret, so clearing it really clears it — and an ntfy
        # channel without a topic can never deliver.
        ntfy = _create(
            client, auth_headers, target="ntfy", config={"topic": "printstash"}
        ).json()["id"]

        response = client.patch(
            f"/api/v1/notifications/channels/{ntfy}",
            json={"config": {"topic": ""}},
            headers=auth_headers,
        )

        assert response.status_code == 400, response.text
        assert "topic" in response.json()["detail"]

    def test_reports_an_unknown_channel_as_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.patch(
            "/api/v1/notifications/channels/9999",
            json={"name": "Ghost"},
            headers=auth_headers,
        )

        assert response.status_code == 404, response.text

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders, channel_id: int
    ) -> None:
        response = client.patch(
            f"/api/v1/notifications/channels/{channel_id}",
            json={"name": "Hijacked"},
            headers=user_headers("operator"),
        )

        assert response.status_code == 403, response.text


class TestDeleteChannel:
    def test_deletes_the_channel(
        self, client: TestClient, auth_headers: dict[str, str], channel_id: int
    ) -> None:
        response = client.delete(
            f"/api/v1/notifications/channels/{channel_id}", headers=auth_headers
        )

        assert response.status_code == 204, response.text
        assert (
            client.get("/api/v1/notifications/channels", headers=auth_headers).json()
            == []
        )

    def test_deletes_only_the_history_of_that_channel(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_notification_channel,
        make_notification_delivery,
    ) -> None:
        gone, kept = (make_notification_channel() for _ in range(2))
        for channel in (gone, gone, kept):
            make_notification_delivery(channel)

        response = client.delete(
            f"/api/v1/notifications/channels/{gone.id}", headers=auth_headers
        )

        assert response.status_code == 204, response.text
        assert db_session.exec(select(NotificationDelivery.channel_id)).all() == [
            kept.id
        ]

    def test_reports_an_unknown_channel_as_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.delete(
            "/api/v1/notifications/channels/9999", headers=auth_headers
        )

        assert response.status_code == 404, response.text

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders, channel_id: int
    ) -> None:
        response = client.delete(
            f"/api/v1/notifications/channels/{channel_id}",
            headers=user_headers("operator"),
        )

        assert response.status_code == 403, response.text


class TestTestChannel:
    def test_sends_to_the_stored_url(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        channel_id: int,
        delivery_target,
    ) -> None:
        assert delivery_target(client, auth_headers, channel_id) == WEBHOOK_URL

    def test_reports_an_unknown_channel_as_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/notifications/channels/9999/test", headers=auth_headers
        )

        assert response.status_code == 404, response.text

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders, channel_id: int
    ) -> None:
        response = client.post(
            f"/api/v1/notifications/channels/{channel_id}/test",
            headers=user_headers("operator"),
        )

        assert response.status_code == 403, response.text


class TestTelegramChatChannel:
    """A chat of the installation's bot is a channel that holds no credential."""

    @pytest.fixture
    def bot(self, make_telegram_bot) -> TelegramBot:
        return make_telegram_bot()

    @pytest.fixture
    def chat(self, bot, make_telegram_chat, make_user) -> TelegramChat:
        return make_telegram_chat(make_user("ana"))

    @pytest.fixture
    def edit(self, client: TestClient, auth_headers: dict[str, str], chat):
        def _edit(**fields: object):
            return client.patch(
                f"/api/v1/notifications/channels/{chat.channel_id}",
                headers=auth_headers,
                json=fields,
            )

        return _edit

    @pytest.mark.parametrize("path", ["", "/channels"])
    def test_every_list_says_which_channels_are_chats(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        channel_id: int,
        chat: TelegramChat,
        make_telegram_chat,
        path: str,
    ) -> None:
        group = make_telegram_chat()

        body = client.get(f"/api/v1/notifications{path}", headers=auth_headers).json()

        rows = body if path else body["channels"]
        assert {row["id"]: row["telegram_chat"] for row in rows} == {
            channel_id: None,
            chat.channel_id: "person",
            group.channel_id: "group",
        }

    @pytest.mark.parametrize(
        "change",
        [
            {"name": "My phone"},
            {"events": ["print_failed"]},
            {"printer_ids": [3]},
            {"enabled": False},
            {"include_photo": False},
        ],
        ids=lambda change: next(iter(change)),
    )
    def test_everything_but_the_address_can_be_edited(
        self, edit, change: dict[str, object]
    ) -> None:
        response = edit(**change)

        assert response.status_code == 200, response.text
        body = response.json()
        assert {key: body[key] for key in change} == change
        assert body["telegram_chat"] == "person"

    @pytest.mark.parametrize(
        "config",
        [
            {"chat_id": "99"},
            {"bot_token": "1:other"},
            {"bot_token": MASK, "chat_id": "99"},
        ],
        ids=["chat", "token", "masked-token"],
    )
    def test_the_address_cannot_be_edited(
        self, edit, db_session: Session, chat: TelegramChat, config: dict[str, str]
    ) -> None:
        response = edit(name="Stolen", config=config)

        assert response.status_code == 400, response.text
        db_session.expire_all()
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        assert (channel.config_json, channel.name) == ("{}", "Telegram · ana")

    def test_saving_it_as_it_was_read_changes_nothing(
        self, edit, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        [read] = client.get(
            "/api/v1/notifications/channels", headers=auth_headers
        ).json()

        response = edit(config=read["config"], events=read["events"])

        assert response.status_code == 200, response.text
        assert response.json()["config"] == {}

    def test_it_must_keep_one_event(self, edit) -> None:
        assert edit(events=[]).status_code == 400

    def test_a_test_message_comes_from_the_bot(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        bot: TelegramBot,
        chat: TelegramChat,
        delivery_target,
    ) -> None:
        url = delivery_target(client, auth_headers, chat.channel_id)

        assert url == f"https://api.telegram.org/bot{bot.access_token}/sendMessage"

    def test_a_test_without_the_bot_reports_the_failure(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_telegram_chat,
    ) -> None:
        orphan = make_telegram_chat()

        response = client.post(
            f"/api/v1/notifications/channels/{orphan.channel_id}/test",
            headers=auth_headers,
        )

        assert response.json() == {
            "ok": False,
            "failure": "render_failed",
            "http_status": None,
        }

    def test_no_answer_holds_the_token(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        bot: TelegramBot,
        chat: TelegramChat,
        edit,
        make_notification_delivery,
        db_session: Session,
        delivery_target,
    ) -> None:
        channel = db_session.get_one(NotificationChannel, chat.channel_id)
        make_notification_delivery(channel)
        delivery_target(client, auth_headers, chat.channel_id)

        answers = [
            edit(name="My phone"),
            *(
                client.get(f"/api/v1/notifications{path}", headers=auth_headers)
                for path in ("", "/channels", "/deliveries")
            ),
        ]

        assert [answer.status_code for answer in answers] == [200] * 4
        assert not any(bot.access_token in answer.text for answer in answers)

    def test_deleting_it_unlinks_the_chat(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        chat: TelegramChat,
    ) -> None:
        response = client.delete(
            f"/api/v1/notifications/channels/{chat.channel_id}", headers=auth_headers
        )

        assert response.status_code == 204, response.text
        assert db_session.exec(select(TelegramChat.id)).all() == []


class TestListDeliveries:
    def test_returns_an_empty_list_with_no_deliveries(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert (
            client.get("/api/v1/notifications/deliveries", headers=auth_headers).json()
            == []
        )

    @pytest.mark.parametrize(
        "limit", [pytest.param(0, id="below-min"), pytest.param(500, id="above-max")]
    )
    def test_clamps_the_limit_into_range(
        self, client: TestClient, auth_headers: dict[str, str], limit: int
    ) -> None:
        response = client.get(
            f"/api/v1/notifications/deliveries?limit={limit}", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert len(response.json()) <= 200

    def test_rejects_a_non_superuser(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.get(
            "/api/v1/notifications/deliveries", headers=user_headers("operator")
        )

        assert response.status_code == 403, response.text


@pytest.fixture(params=["channel", "settings"])
def notification_edit_resource(request, client, auth_headers):
    if request.param == "channel":
        response = _create(client, auth_headers)
        assert response.status_code == 201, response.text
        row = response.json()
        return (
            f"/api/v1/notifications/channels/{row['id']}",
            row,
            f"notification-channel-{row['id']}",
            "PATCH",
        )
    response = client.get("/api/v1/notifications", headers=auth_headers)
    assert response.status_code == 200, response.text
    return "/api/v1/notifications", response.json(), "notification-settings", "PUT"


def _notification_base(row, aggregate):
    return {
        "X-PrintStash-Edit-Contract": "conditional-v1",
        "If-Match": f'"{aggregate}-e{row["edit_epoch"]}-v{row["edit_version"]}"',
    }


def _read_notification_resource(client, headers, aggregate):
    body = client.get("/api/v1/notifications", headers=headers).json()
    return (
        body["channels"][0] if aggregate.startswith("notification-channel-") else body
    )


class TestNotificationEditing:
    def test_publishes_an_editing_base(self, notification_edit_resource):
        _, row, _, _ = notification_edit_resource
        assert len(row["edit_epoch"]) == 32
        assert row["edit_version"] > 0

    def test_accepts_the_captured_notification_base(
        self, client, auth_headers, notification_edit_resource
    ):
        url, row, aggregate, method = notification_edit_resource
        result = client.request(
            method,
            url,
            headers={**auth_headers, **_notification_base(row, aggregate)},
            json={"enabled": not row["enabled"]},
        )
        assert result.status_code == 200, result.text
        assert result.json()["enabled"] is not row["enabled"]
        assert result.json()["edit_version"] > row["edit_version"]
        assert result.json()["edit_epoch"] == row["edit_epoch"]

    def test_rejects_a_replayed_notification_base(
        self, client, auth_headers, notification_edit_resource
    ):
        url, row, aggregate, method = notification_edit_resource
        headers = {**auth_headers, **_notification_base(row, aggregate)}
        accepted = client.request(
            method, url, headers=headers, json={"enabled": not row["enabled"]}
        )
        assert accepted.status_code == 200, accepted.text

        rejected = client.request(
            method, url, headers=headers, json={"enabled": row["enabled"]}
        )

        assert rejected.status_code == 412, rejected.text
        assert (
            _read_notification_resource(client, auth_headers, aggregate)["enabled"]
            is not row["enabled"]
        )
        assert rejected.json()["detail"] == "edit_conflict"

    def test_requires_the_opted_in_base(
        self, client, auth_headers, notification_edit_resource
    ):
        url, row, _, method = notification_edit_resource
        result = client.request(
            method,
            url,
            headers={**auth_headers, "X-PrintStash-Edit-Contract": "conditional-v1"},
            json={"enabled": not row["enabled"]},
        )
        assert result.status_code == 428, result.text

    def test_advances_legacy_notification_writes(
        self, client, auth_headers, notification_edit_resource
    ):
        url, row, aggregate, method = notification_edit_resource
        accepted = client.request(
            method, url, headers=auth_headers, json={"enabled": not row["enabled"]}
        )
        assert accepted.status_code == 200, accepted.text

        result = client.request(
            method,
            url,
            headers={**auth_headers, **_notification_base(row, aggregate)},
            json={"enabled": row["enabled"]},
        )

        assert result.status_code == 412, result.text

    def test_ignores_delivery_telemetry_for_edits(
        self, client, auth_headers, make_notification_channel, db_session
    ):
        channel = make_notification_channel(events=["print_completed"])
        row = client.get("/api/v1/notifications/channels", headers=auth_headers).json()[
            0
        ]
        channel.last_status = "sent"
        channel.consecutive_failures = 2
        db_session.add(channel)
        db_session.commit()

        result = client.patch(
            f"/api/v1/notifications/channels/{channel.id}",
            headers={
                **auth_headers,
                **_notification_base(row, f"notification-channel-{channel.id}"),
            },
            json={"name": "Edited"},
        )

        assert result.status_code == 200, result.text
        assert result.json()["name"] == "Edited"

    def test_detects_automatic_channel_disabling(
        self, client, auth_headers, make_notification_channel, db_session
    ):
        channel = make_notification_channel(events=["print_completed"])
        row = client.get("/api/v1/notifications/channels", headers=auth_headers).json()[
            0
        ]
        channel.enabled = False
        db_session.add(channel)
        db_session.commit()

        result = client.patch(
            f"/api/v1/notifications/channels/{channel.id}",
            headers={
                **auth_headers,
                **_notification_base(row, f"notification-channel-{channel.id}"),
            },
            json={"enabled": True},
        )

        assert result.status_code == 412, result.text

    @pytest.mark.parametrize(
        "tag",
        [
            '"wrong-e' + "a" * 32 + '-v1"',
            'W/"value"',
            '"notification-settings-e' + "a" * 32 + '-v999999999999999999999999"',
        ],
        ids=["wrong-aggregate", "weak", "overflow"],
    )
    def test_rejects_malformed_notification_preconditions(
        self, client, auth_headers, notification_edit_resource, tag
    ):
        url, row, _, method = notification_edit_resource
        result = client.request(
            method,
            url,
            headers={**auth_headers, "If-Match": tag},
            json={"enabled": not row["enabled"]},
        )
        assert result.status_code == 412, result.text

    def test_rejects_restored_database_history(
        self, client, auth_headers, notification_edit_resource, db_session
    ):
        url, row, aggregate, method = notification_edit_resource
        revision = db_session.exec(select(LibraryRevision)).one()
        revision.epoch = "b" * 32
        db_session.add(revision)
        db_session.commit()

        result = client.request(
            method,
            url,
            headers={**auth_headers, **_notification_base(row, aggregate)},
            json={"enabled": not row["enabled"]},
        )

        assert result.status_code == 412, result.text

    def test_rejects_a_recreated_channel_identity(
        self, client, auth_headers, make_notification_channel, db_session
    ):
        original = make_notification_channel(events=["print_completed"])
        channel_id = original.id
        row = client.get("/api/v1/notifications/channels", headers=auth_headers).json()[
            0
        ]
        db_session.delete(original)
        db_session.commit()
        replacement = make_notification_channel(
            id=channel_id, events=["print_completed"]
        )

        result = client.patch(
            f"/api/v1/notifications/channels/{replacement.id}",
            headers={
                **auth_headers,
                **_notification_base(row, f"notification-channel-{channel_id}"),
            },
            json={"name": "Old draft"},
        )

        assert result.status_code == 412, result.text

    def test_rolls_back_an_invalid_notification_save(
        self, client, auth_headers, make_notification_channel
    ):
        channel = make_notification_channel(events=["print_completed"])
        row = client.get("/api/v1/notifications/channels", headers=auth_headers).json()[
            0
        ]

        result = client.patch(
            f"/api/v1/notifications/channels/{channel.id}",
            headers={
                **auth_headers,
                **_notification_base(row, f"notification-channel-{channel.id}"),
            },
            json={"config": {"url": "invalid"}},
        )

        assert result.status_code == 400, result.text
        current = client.get(
            "/api/v1/notifications/channels", headers=auth_headers
        ).json()[0]
        assert current["edit_version"] == row["edit_version"]
        assert current["config"] == row["config"]

    def test_isolates_notification_aggregate_versions(
        self,
        client,
        auth_headers,
        notification_edit_resource,
        make_notification_channel,
        make_system_config,
        db_session,
    ):
        url, row, aggregate, method = notification_edit_resource
        make_notification_channel(events=["print_completed"], name="Unrelated channel")
        config = make_system_config(
            currency="EUR", ai_search_settings_json='{"enabled":false}'
        )
        config.currency = "GBP"
        config.ai_search_settings_json = '{"enabled":true}'
        db_session.add(config)
        db_session.commit()

        result = client.request(
            method,
            url,
            headers={**auth_headers, **_notification_base(row, aggregate)},
            json={"enabled": not row["enabled"]},
        )

        assert result.status_code == 200, result.text
        assert result.json()["enabled"] is not row["enabled"]


class TestAlertReach:
    @pytest.fixture
    def reach(self, client, make_printer, make_user, headers_for, grant_printer_role):
        """What a person who may only watch the printer is told."""
        viewer = make_user("viewer")
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.VIEW)

        def ask() -> str:
            response = client.get(
                "/api/v1/notifications/reach",
                params={"event": "print_failure_suspected", "printer_id": printer.id},
                headers=headers_for(viewer),
            )
            assert response.status_code == 200, response.text
            return response.json()["reach"]

        return ask

    @pytest.mark.parametrize(
        ("channel", "expected"),
        [
            pytest.param(None, "no_channel", id="none"),
            pytest.param(
                {"events": ["print_failure_suspected"]}, "sent", id="subscribed"
            ),
            pytest.param({"events": ["print_failed"]}, "not_chosen", id="other-event"),
            pytest.param(
                {"events": ["print_failure_suspected"], "enabled": False},
                "no_channel",
                id="switched-off",
            ),
            pytest.param(
                {"events": ["print_failure_suspected"], "printer_ids_json": "[999]"},
                "no_channel",
                id="another-printer",
            ),
        ],
    )
    def test_answers_as_delivery_would(
        self, db_session, make_notification_channel, reach, channel, expected
    ) -> None:
        set_notifications_enabled(db_session, True)
        if channel is not None:
            make_notification_channel(**channel)

        assert reach() == expected

    def test_nothing_leaves_while_notifications_are_off(
        self, make_notification_channel, reach
    ) -> None:
        make_notification_channel(events=["print_failure_suspected"])

        assert reach() == "no_channel"

    def test_a_printer_without_access_is_refused(
        self, client: TestClient, make_printer, user_headers
    ) -> None:
        response = client.get(
            "/api/v1/notifications/reach",
            params={"event": "print_failed", "printer_id": make_printer().id},
            headers=user_headers("stranger"),
        )

        assert response.status_code == 403
