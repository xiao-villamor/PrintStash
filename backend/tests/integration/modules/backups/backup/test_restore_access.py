"""A restore never makes a credential work that had stopped working.

The archive holds the sessions, keys and links of the day it was taken. Each test
issues a credential the way its user would, takes a backup, changes something, and
then presents the same credential again after the restore.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AuthorizationParams, TokenError
from pydantic import AnyUrl
from sqlalchemy import text
from sqlmodel import Session, delete, select
from starlette.websockets import WebSocketDisconnect

from app.api.live_access import ACCESS_UNVERIFIABLE, ACCESS_WITHDRAWN
from app.core.time import utcnow
from app.db.models import (
    ApiKey,
    AuditLog,
    BotLocale,
    BrowserDevice,
    Collection,
    File,
    InsightKind,
    InsightSubscription,
    McpOAuthRecord,
    NotificationChannel,
    NotificationDelivery,
    PrinterBedLabel,
    RefreshToken,
    ShareLink,
    TelegramButton,
    TelegramChat,
    TelegramPairing,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.analytics.insight_subscriptions import set_insight_subscription
from app.modules.backups.backup import creation, restore_journal
from app.modules.backups.backup import snapshot as backup_snapshot
from app.modules.identity import mcp_oauth
from app.modules.identity.mcp_oauth import READ_SCOPE, PrintStashOAuth
from app.modules.ingestion import provider_connections
from app.modules.telegram import links as telegram_links
from app.modules.telegram.api import BotIdentity
from tests._bounds import received_until_closed
from tests.factories import (
    build_collection,
    build_notification_channel,
    build_notification_delivery,
    build_printer,
    build_telegram_bot,
    build_telegram_button,
    build_telegram_chat,
    build_telegram_pairing,
    build_user,
)
from tests.factories.identity import PASSWORD
from tests.integration._backup_harness import (
    BackupEnv,
    archive_from_revision,
    backup_admin_headers,
    seed_model_with_blob,
)

ADMIN = "backup-admin"
MEMBER = "member"
RESOURCE = "https://vault.example.test/mcp"
BEFORE_MCP_GRANTS = "9e25c7ef82c6"
CLOSED = "restore.access_closed"


@dataclass
class Vault:
    """The running vault, as somebody holding credentials for it sees it."""

    env: BackupEnv
    app: FastAPI
    admin: dict[str, str]
    model_id: int

    def client(self) -> TestClient:
        return TestClient(self.app)

    def sign_in(self, username: str = ADMIN) -> dict[str, str]:
        response = self.client().post(
            "/api/v1/auth/login", json={"username": username, "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        return response.json()

    def headers(self, username: str = ADMIN) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.sign_in(username)['access_token']}"}

    def signed_in(self, access_token: str) -> bool:
        response = self.client().get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {access_token}"}
        )
        assert response.status_code in {200, 401}, response.text
        return response.status_code == 200

    def refreshes(self, refresh_token: str) -> bool:
        response = self.client().post(
            "/api/v1/auth/refresh", json={"refresh_token": refresh_token}
        )
        assert response.status_code in {200, 401}, response.text
        return response.status_code == 200

    def restore(self, backup_id: str, headers: dict[str, str] | None = None) -> int:
        return (
            self.client()
            .post(f"/api/v1/backups/{backup_id}/restore", headers=headers or self.admin)
            .status_code
        )

    def set_generation(self, value: int) -> None:
        with self.env.new_session() as session:
            admin = session.exec(select(User).where(User.username == ADMIN)).one()
            admin.auth_version = value
            session.add(admin)
            session.commit()

    def closures(self) -> list[dict[str, object]]:
        with self.env.new_session() as session:
            rows = session.exec(select(AuditLog).where(AuditLog.action == CLOSED)).all()
        return [json.loads(row.diff_json) for row in rows]


@dataclass(frozen=True)
class Credential:
    """Something handed to another system, with how to use it and take it back."""

    secret: str
    works: Callable[[], bool]
    revoke: Callable[[dict[str, str]], None]


Issue = Callable[[Vault, dict[str, str]], Credential]


@pytest.fixture
def vault(backup_env: BackupEnv, app: FastAPI) -> Vault:
    model_id, _ = seed_model_with_blob(backup_env, name="Widget", content=b"solid w\n")
    admin = backup_admin_headers(backup_env, username=ADMIN)
    with backup_env.new_session() as session:
        build_user(session, MEMBER)
    return Vault(backup_env, app, admin, model_id)


def _ok(response) -> dict:
    assert response.is_success, response.text
    return response.json() if response.content else {}


def _account_key(vault: Vault, headers: dict[str, str]) -> Credential:
    client = vault.client()
    key = _ok(
        client.post("/api/v1/auth/api-keys", headers=headers, json={"name": "slicer"})
    )
    username = _ok(client.get("/api/v1/auth/me", headers=headers))["username"]

    def works() -> bool:
        response = vault.client().post(
            "/api/v1/auth/login", json={"username": username, "api_key": key["api_key"]}
        )
        assert response.status_code in {200, 401}, response.text
        return response.status_code == 200

    return Credential(
        key["api_key"],
        works,
        lambda by: _ok(
            vault.client().delete(f"/api/v1/auth/api-keys/{key['id']}", headers=by)
        ),
    )


def _library_key(vault: Vault, headers: dict[str, str]) -> Credential:
    key = _ok(
        vault.client().post(
            "/api/v1/auth/api-keys",
            headers=headers,
            json={"name": "reader", "access": "library_read"},
        )
    )

    def works() -> bool:
        response = vault.client().get(
            f"/api/v1/models/{vault.model_id}",
            headers={"Authorization": f"Bearer {key['api_key']}"},
        )
        assert response.status_code in {200, 401}, response.text
        return response.status_code == 200

    return Credential(
        key["api_key"],
        works,
        lambda by: _ok(
            vault.client().delete(f"/api/v1/auth/api-keys/{key['id']}", headers=by)
        ),
    )


def _paired_browser(vault: Vault, headers: dict[str, str]) -> Credential:
    client = vault.client()
    code = _ok(client.post("/api/v1/browser-pairings", headers=headers))["code"]
    paired = _ok(
        client.post(
            "/api/v1/browser-pairings/claim", json={"code": code, "name": "laptop"}
        )
    )

    def works() -> bool:
        response = vault.client().get(
            "/api/v1/inbox/capture-capabilities",
            headers={"Authorization": f"Bearer {paired['credential']}"},
        )
        assert response.status_code in {200, 401}, response.text
        return response.status_code == 200

    return Credential(
        paired["credential"],
        works,
        lambda by: _ok(
            vault.client().delete(
                f"/api/v1/browser-pairings/{paired['device']['id']}", headers=by
            )
        ),
    )


def _share_link(vault: Vault, headers: dict[str, str]) -> Credential:
    link = _ok(
        vault.client().post(
            f"/api/v1/models/{vault.model_id}/shares",
            headers=headers,
            json={"expires_in_days": 7, "allow_download": True},
        )
    )

    def works() -> bool:
        response = vault.client().get(f"/api/v1/share/{link['token']}")
        assert response.status_code in {200, 404}, response.text
        return response.status_code == 200

    return Credential(
        link["token"],
        works,
        lambda by: _ok(
            vault.client().delete(f"/api/v1/shares/{link['id']}", headers=by)
        ),
    )


def _shelf(vault: Vault) -> int:
    with vault.env.new_session() as session:
        shelf = session.exec(
            select(Collection).where(Collection.slug == "shelf")
        ).first()
        return stored_id(shelf or build_collection(session, "Shelf"))


def _collection_link(vault: Vault, headers: dict[str, str]) -> Credential:
    shares = f"/api/v1/collections/{_shelf(vault)}/shares"
    link = _ok(vault.client().post(shares, headers=headers, json={}))

    def works() -> bool:
        response = vault.client().get(f"/api/v1/shared-collections/{link['token']}")
        assert response.status_code in {200, 404}, response.text
        return response.status_code == 200

    return Credential(
        link["token"],
        works,
        lambda by: _ok(vault.client().delete(f"{shares}/{link['id']}", headers=by)),
    )


def _bed_label(vault: Vault, headers: dict[str, str]) -> Credential:
    with vault.env.new_session() as session:
        printer_id = stored_id(build_printer(session, "Bench"))
    path = f"/api/v1/printers/{printer_id}/bed-label"
    made = _ok(vault.client().post(path, headers=headers, json={"access": "label"}))
    token = made["path"].removeprefix("/bed/")

    def works() -> bool:
        response = vault.client().get(f"/api/v1/bed-labels/{token}")
        assert response.status_code in {200, 404}, response.text
        return response.status_code == 200

    return Credential(
        token, works, lambda by: _ok(vault.client().delete(path, headers=by))
    )


OWNED = [_account_key, _library_key, _paired_browser]
HANDED_OUT = [*OWNED, _share_link, _collection_link, _bed_label]


@dataclass
class McpGrant:
    provider: PrintStashOAuth
    access: str
    refresh: str

    def works(self) -> bool:
        return self.provider._access(self.access) is not None

    def rotate(self) -> bool:
        stored = mcp_oauth._read(mcp_oauth.Kind.REFRESH, self.refresh)
        if stored is None:
            return False
        record = mcp_oauth.UserRefresh.model_validate(
            {**json.loads(stored), "token": self.refresh}
        )
        try:
            tokens = self.provider._refresh(record, [])
        except TokenError:
            return False
        assert tokens.refresh_token is not None
        self.access, self.refresh = tokens.access_token, tokens.refresh_token
        return True


def _mcp_grant(vault: Vault, username: str = MEMBER) -> McpGrant:
    provider = PrintStashOAuth(RESOURCE)
    with vault.env.new_session() as session:
        user = session.exec(select(User).where(User.username == username)).one()
        tokens = provider._issue(
            session,
            user,
            "test-client",
            [READ_SCOPE],
            uuid4().hex,
            int(time.time()) + 600,
        )
    assert tokens.refresh_token is not None
    return McpGrant(provider, tokens.access_token, tokens.refresh_token)


def _forget_everything_issued(vault: Vault) -> None:
    """Leave the database of a fresh installation, which issued none of these."""
    with vault.env.new_session() as session:
        for table in (
            ApiKey,
            BrowserDevice,
            PrinterBedLabel,
            ShareLink,
            McpOAuthRecord,
            RefreshToken,
        ):
            session.exec(delete(table))
        session.commit()


class TestRestoredSessions:
    @pytest.mark.parametrize(
        ("archived", "live"),
        [(0, 0), (0, 1), (2, 7), (5, 0)],
        ids=["same", "one_sign_out_later", "many_sign_outs_later", "behind_archive"],
    )
    def test_refuses_every_session_issued_before(
        self, vault: Vault, archived: int, live: int
    ) -> None:
        vault.set_generation(archived)
        issued = [vault.sign_in()]
        backup = creation.create_backup()
        vault.set_generation(live)
        issued.append(vault.sign_in())
        current = {"Authorization": f"Bearer {issued[-1]['access_token']}"}

        assert vault.restore(backup.id, current) == 200

        assert not any(vault.signed_in(item["access_token"]) for item in issued)
        assert not any(vault.refreshes(item["refresh_token"]) for item in issued)
        fresh = vault.sign_in()
        assert vault.signed_in(fresh["access_token"])
        assert vault.refreshes(fresh["refresh_token"])

    def test_signing_out_later_never_reaches_an_old_generation(
        self, vault: Vault
    ) -> None:
        backup = creation.create_backup()
        vault.set_generation(1)
        issued = vault.sign_in()["access_token"]
        vault.restore(backup.id, {"Authorization": f"Bearer {issued}"})

        for _ in range(3):
            _ok(vault.client().post("/api/v1/auth/logout", headers=vault.headers()))

            assert not vault.signed_in(issued)

    def test_refuses_a_socket_ticket_issued_before(self, vault: Vault) -> None:
        ticket = _ok(vault.client().post("/api/v1/events/ticket", headers=vault.admin))[
            "ticket"
        ]
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        with pytest.raises(WebSocketDisconnect) as closed:
            with vault.client().websocket_connect(f"/api/v1/events/ws?ticket={ticket}"):
                pass
        assert closed.value.code == 1008

    @pytest.mark.parametrize("stream", ["events", "printer"])
    def test_closes_a_socket_that_was_already_open(
        self, vault: Vault, stream: str
    ) -> None:
        with vault.env.new_session() as session:
            printer_id = build_printer(session).id
        path, ticket_path = {
            "events": ("/api/v1/events/ws", "/api/v1/events/ticket"),
            "printer": (
                f"/api/v1/printers/{printer_id}/ws",
                f"/api/v1/printers/{printer_id}/ws-ticket",
            ),
        }[stream]
        backup = creation.create_backup()
        client = vault.client()
        ticket = _ok(client.post(ticket_path, headers=vault.admin))["ticket"]

        with client.websocket_connect(f"{path}?ticket={ticket}") as socket:
            assert vault.restore(backup.id) == 200
            _, code = received_until_closed(socket)

        assert code in {ACCESS_WITHDRAWN, ACCESS_UNVERIFIABLE}


class TestRestoredCredentials:
    @pytest.mark.parametrize("issue", HANDED_OUT)
    def test_refuses_a_credential_revoked_since_the_backup(
        self, vault: Vault, issue: Issue
    ) -> None:
        credential = issue(vault, vault.admin)
        backup = creation.create_backup()
        credential.revoke(vault.admin)
        assert not credential.works()

        assert vault.restore(backup.id) == 200

        assert not credential.works()

    @pytest.mark.parametrize("issue", HANDED_OUT)
    def test_keeps_a_credential_that_still_worked(
        self, vault: Vault, issue: Issue
    ) -> None:
        credential = issue(vault, vault.admin)
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        assert credential.works()

    @pytest.mark.parametrize("issue", OWNED)
    @pytest.mark.parametrize("remove", [False, True], ids=["disabled", "removed"])
    def test_refuses_a_credential_whose_owner_lost_access(
        self, vault: Vault, issue: Issue, remove: bool
    ) -> None:
        credential = issue(vault, vault.headers(MEMBER))
        with vault.env.new_session() as session:
            member = session.exec(select(User).where(User.username == MEMBER)).one()
        backup = creation.create_backup()
        _ok(
            vault.client().delete(
                f"/api/v1/admin/users/{member.id}",
                headers=vault.admin,
                params={"remove": remove},
            )
        )

        assert vault.restore(backup.id) == 200

        assert vault.sign_in(MEMBER)["access_token"]
        assert not credential.works()

    def test_refuses_a_share_of_a_model_trashed_since(self, vault: Vault) -> None:
        link = _share_link(vault, vault.admin)
        backup = creation.create_backup()
        _ok(
            vault.client().delete(
                f"/api/v1/models/{vault.model_id}", headers=vault.admin
            )
        )
        assert not link.works()

        assert vault.restore(backup.id) == 200

        assert not link.works()

    def test_refuses_a_link_to_a_collection_trashed_since(self, vault: Vault) -> None:
        link = _collection_link(vault, vault.admin)
        backup = creation.create_backup()
        _ok(
            vault.client().delete(
                f"/api/v1/collections/{_shelf(vault)}", headers=vault.admin
            )
        )
        assert not link.works()

        assert vault.restore(backup.id) == 200

        assert not link.works()

    @pytest.mark.parametrize("issue", HANDED_OUT)
    def test_refuses_what_a_fresh_installation_never_issued(
        self, vault: Vault, issue: Issue
    ) -> None:
        credential = issue(vault, vault.admin)
        backup = creation.create_backup()
        _forget_everything_issued(vault)

        assert vault.restore(backup.id) == 200

        assert not credential.works()

    def test_a_bed_label_keeps_asking_for_an_account(self, vault: Vault) -> None:
        label = _bed_label(vault, vault.admin)
        backup = creation.create_backup()
        path = _ok(vault.client().get("/api/v1/printers", headers=vault.admin))
        printer_id = path[0]["id"]
        _ok(
            vault.client().patch(
                f"/api/v1/printers/{printer_id}/bed-label",
                headers=vault.admin,
                json={"access": "account", "photo_access": "camera"},
            )
        )

        assert vault.restore(backup.id) == 200

        response = vault.client().get(f"/api/v1/bed-labels/{label.secret}")
        assert response.status_code == 401
        current = _ok(
            vault.client().get(
                f"/api/v1/printers/{printer_id}/bed-label", headers=vault.headers()
            )
        )
        assert current["photo_access"] == "camera"

    def test_stays_the_same_when_restored_again(self, vault: Vault) -> None:
        kept, revoked = (_account_key(vault, vault.admin) for _ in range(2))
        backup = creation.create_backup()
        revoked.revoke(vault.admin)

        for _ in range(2):
            assert vault.restore(backup.id, vault.headers()) == 200

            assert kept.works()
            assert not revoked.works()

    def test_refuses_a_slicer_link_issued_before(self, vault: Vault) -> None:
        with vault.env.new_session() as session:
            file_id = session.exec(select(File.id)).one()

        def link() -> str:
            return _ok(
                vault.client().get(
                    f"/api/v1/files/{file_id}/slicer-url", headers=vault.headers()
                )
            )["url"]

        backup = creation.create_backup()
        issued = link()
        assert vault.client().get(issued).status_code == 200

        assert vault.restore(backup.id) == 200

        assert vault.client().get(issued).status_code == 401
        assert vault.client().get(link()).status_code == 200


class TestRestoredMcpGrants:
    def test_keeps_a_grant_whose_tokens_rotated_since(self, vault: Vault) -> None:
        grant = _mcp_grant(vault)
        archived = McpGrant(grant.provider, grant.access, grant.refresh)
        backup = creation.create_backup()
        assert grant.rotate()

        assert vault.restore(backup.id) == 200

        assert not archived.works()
        assert not archived.rotate()
        assert grant.works()
        assert grant.rotate()
        assert grant.works()

    def test_refuses_a_grant_revoked_since(self, vault: Vault) -> None:
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        access = grant.provider._access(grant.access)
        assert access is not None
        grant.provider._revoke(access)

        assert vault.restore(backup.id) == 200

        assert not grant.works()
        assert not grant.rotate()

    def test_restores_past_a_grant_whose_key_was_lost(self, vault: Vault) -> None:
        lost, readable = _mcp_grant(vault), _mcp_grant(vault)
        backup = creation.create_backup()
        with vault.env.new_session() as session:
            for key in (
                mcp_oauth._key(mcp_oauth.Kind.ACCESS, lost.access),
                mcp_oauth._key(mcp_oauth.Kind.REFRESH, lost.refresh),
            ):
                session.connection().execute(
                    text("UPDATE mcp_oauth_records SET payload = :p WHERE key = :key"),
                    {
                        "p": "enc:v1:"
                        + Fernet(Fernet.generate_key()).encrypt(b"{}").decode(),
                        "key": key,
                    },
                )
            session.commit()

        assert vault.restore(backup.id) == 200

        assert not lost.works()
        assert readable.works()

    def test_refuses_a_grant_its_owner_signed_out_of(self, vault: Vault) -> None:
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        _ok(vault.client().post("/api/v1/auth/logout", headers=vault.headers(MEMBER)))
        assert not grant.works()

        assert vault.restore(backup.id) == 200

        assert not grant.works()
        assert not grant.rotate()

    def test_drops_a_grant_the_backup_does_not_know(self, vault: Vault) -> None:
        backup = creation.create_backup()
        grant = _mcp_grant(vault)

        assert vault.restore(backup.id) == 200

        assert not grant.works()
        assert not grant.rotate()

    def test_refuses_what_a_fresh_installation_never_issued(self, vault: Vault) -> None:
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        _forget_everything_issued(vault)

        assert vault.restore(backup.id) == 200

        assert not grant.works()
        assert not grant.rotate()


def _rows(vault: Vault, *columns) -> list[set[object]]:
    with vault.env.new_session() as session:
        return [set(session.exec(select(column))) for column in columns]


@dataclass
class LinkedChat:
    """A chat linked before the backup, with everything that hangs from it."""

    vault: Vault
    channel_id: int
    other_channel_id: int

    def linked(self) -> bool:
        """Whether it is still linked. Nothing of it may outlive the link."""
        chats, channels, deliveries, insights = _rows(
            self.vault,
            TelegramChat.channel_id,
            NotificationChannel.id,
            NotificationDelivery.channel_id,
            InsightSubscription.channel_id,
        )
        assert {self.other_channel_id} == (channels & deliveries & insights) - {
            self.channel_id
        }
        alive = {
            self.channel_id in found
            for found in (chats, channels, deliveries, insights)
        }
        assert len(alive) == 1, "part of an unlinked chat was left behind"
        return alive.pop()


def _link(vault: Vault, username: str | None) -> LinkedChat:
    """Link the private chat of ``username``, or a group."""
    with vault.env.new_session() as session:
        admin = session.exec(select(User).where(User.username == ADMIN)).one()
        user = (
            None
            if username is None
            else session.exec(select(User).where(User.username == username)).one()
        )
        build_telegram_bot(session)
        chat = build_telegram_chat(session, user)
        other = build_notification_channel(session)
        for channel_id in (chat.channel_id, stored_id(other)):
            channel = session.get_one(NotificationChannel, channel_id)
            build_notification_delivery(session, channel)
            set_insight_subscription(
                session, admin, channel_id, InsightKind.FILAMENT_DRIFT, True
            )
        return LinkedChat(vault, chat.channel_id, stored_id(other))


def _chat(session: Session) -> TelegramChat:
    return session.exec(select(TelegramChat)).one()


def _member(session: Session) -> User:
    return session.exec(select(User).where(User.username == MEMBER)).one()


def _unlink(session: Session) -> None:
    session.delete(session.get_one(NotificationChannel, _chat(session).channel_id))


def _use_another_bot(session: Session) -> None:
    telegram_links.save_bot(
        session,
        _member(session),
        "2:another-placeholder",
        BotIdentity(2, "another_bot"),
        BotLocale.ENGLISH,
    )


def _use_another_phone(session: Session) -> None:
    _chat(session).chat_id += 1


def _give_the_phone_away(session: Session) -> None:
    _chat(session).user_id = build_user(session, "newcomer").id


def _deactivate(session: Session) -> None:
    _member(session).is_active = False


def _remove(session: Session) -> None:
    _member(session).deleted_at = utcnow()


class TestRestoredTelegramChats:
    @pytest.mark.parametrize("username", [MEMBER, None], ids=["person", "group"])
    def test_keeps_a_chat_that_was_still_linked(
        self, vault: Vault, username: str | None
    ) -> None:
        chat = _link(vault, username)
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        assert chat.linked()
        (closure,) = vault.closures()
        assert closure["telegram_chats_kept"] == 1
        assert closure["telegram_chats_revoked"] == 0

    @pytest.mark.parametrize(
        ("username", "change"),
        [
            pytest.param(MEMBER, _unlink, id="unlinked"),
            pytest.param(None, _unlink, id="group-unlinked"),
            pytest.param(MEMBER, _use_another_bot, id="another-bot"),
            pytest.param(None, _use_another_bot, id="group-of-another-bot"),
            pytest.param(MEMBER, _use_another_phone, id="another-telegram-account"),
            pytest.param(MEMBER, _give_the_phone_away, id="another-person"),
            pytest.param(MEMBER, _deactivate, id="deactivated"),
            pytest.param(MEMBER, _remove, id="removed"),
        ],
    )
    def test_unlinks_a_chat_that_stopped_working_since(
        self,
        vault: Vault,
        username: str | None,
        change: Callable[[Session], None],
    ) -> None:
        chat = _link(vault, username)
        backup = creation.create_backup()
        with vault.env.new_session() as session:
            session.exec(delete(NotificationDelivery))
            change(session)
            session.commit()

        assert vault.restore(backup.id) == 200

        assert not chat.linked()
        (closure,) = vault.closures()
        assert closure["telegram_chats_kept"] == 0
        assert closure["telegram_chats_revoked"] == 1

    def test_unlinks_the_chat_of_an_account_the_backup_has_deactivated(
        self, vault: Vault
    ) -> None:
        chat = _link(vault, MEMBER)
        with vault.env.new_session() as session:
            _deactivate(session)
            session.commit()
        backup = creation.create_backup()
        with vault.env.new_session() as session:
            _member(session).is_active = True
            session.commit()

        assert vault.restore(backup.id) == 200

        assert not chat.linked()

    def test_leaves_no_button_or_invitation_of_before(self, vault: Vault) -> None:
        _link(vault, MEMBER)
        with vault.env.new_session() as session:
            delivery = session.exec(select(NotificationDelivery)).first()
            assert delivery is not None
            chat = _chat(session)
            build_telegram_button(session, chat=chat)
            build_telegram_button(session, chat=chat, delivery_id=delivery.id)
            build_telegram_pairing(session, _member(session))
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        assert _rows(vault, TelegramButton.token, TelegramPairing.id) == [set(), set()]
        (closure,) = vault.closures()
        assert closure["one_time_codes"] == 1


class TestRestoredOneTimeCodes:
    def test_refuses_a_pairing_code_issued_before(self, vault: Vault) -> None:
        code = _ok(
            vault.client().post("/api/v1/browser-pairings", headers=vault.admin)
        )["code"]
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        claimed = vault.client().post(
            "/api/v1/browser-pairings/claim", json={"code": code, "name": "laptop"}
        )
        assert claimed.status_code == 400, claimed.text

    def test_refuses_an_mcp_consent_opened_before(self, vault: Vault) -> None:
        provider, nonce = self._consent()
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        assert provider.review(nonce, None) is None

    def test_refuses_an_mcp_code_issued_before(self, vault: Vault) -> None:
        provider, nonce = self._consent()
        review = provider.review(nonce, None)
        assert review is not None
        with vault.env.new_session() as session:
            member = session.exec(select(User).where(User.username == MEMBER)).one()
            redirect = provider.decide(nonce, review[0], member, approved=True)
        assert redirect is not None
        code = parse_qs(urlsplit(redirect).query)["code"][0]
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        assert mcp_oauth._read(mcp_oauth.Kind.CODE, code) is None

    def test_refuses_a_provider_sign_in_started_before(self, vault: Vault) -> None:
        redirect_uri = "https://vault.example.test/callback"
        with vault.env.new_session() as session:
            admin = session.exec(select(User).where(User.username == ADMIN)).one()
            assert admin.id is not None
            state = provider_connections.begin_oauth(session, admin.id, redirect_uri)
            session.commit()
        backup = creation.create_backup()

        assert vault.restore(backup.id) == 200

        with vault.env.new_session() as session:
            assert (
                provider_connections.consume_oauth(session, state, redirect_uri) is None
            )

    @staticmethod
    def _consent() -> tuple[PrintStashOAuth, str]:
        provider = PrintStashOAuth(RESOURCE)
        nonce = uuid4().hex + "A" * 11
        provider._save_consent(
            nonce,
            mcp_oauth.Consent(
                client_id="test-client",
                client_name="fixture",
                params=AuthorizationParams(
                    state="s",
                    scopes=[READ_SCOPE],
                    code_challenge="A" * 43,
                    redirect_uri=AnyUrl("http://localhost:9000/callback"),
                    redirect_uri_provided_explicitly=True,
                    resource=RESOURCE,
                ),
            ),
        )
        return provider, nonce


@contextmanager
def _losing(monkeypatch: pytest.MonkeyPatch, event: str) -> Iterator[None]:
    append = restore_journal._append_restore_journal

    def lose(path: Path, entry: dict[str, object]) -> None:
        if entry.get("event") == event:
            raise OSError("power lost")
        append(path, entry)

    with monkeypatch.context() as crash:
        crash.setattr(restore_journal, "_append_restore_journal", lose)
        yield


def _stored_access(vault: Vault) -> list[dict[str, object]]:
    with vault.env.new_session() as session:
        return [
            row.model_dump(exclude={"updated_at"})
            for table in (
                User,
                RefreshToken,
                ApiKey,
                BrowserDevice,
                ShareLink,
                McpOAuthRecord,
            )
            for row in session.exec(select(table)).all()
        ]


class TestInterruptedRestore:
    @pytest.mark.parametrize(
        ("event", "swapped"),
        [("database_swap_intent", False), ("database_active", True)],
        ids=["before_the_swap", "after_the_swap"],
    )
    def test_leaves_the_same_access_once_resumed(
        self,
        vault: Vault,
        monkeypatch: pytest.MonkeyPatch,
        event: str,
        swapped: bool,
    ) -> None:
        kept, revoked = (_account_key(vault, vault.admin) for _ in range(2))
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        revoked.revoke(vault.admin)
        issued = vault.sign_in()
        current = {"Authorization": f"Bearer {issued['access_token']}"}
        with _losing(monkeypatch, event):
            assert vault.restore(backup.id, current) != 200

        assert vault.signed_in(issued["access_token"]) is not swapped
        resume = vault.headers() if swapped else current
        assert vault.restore(backup.id, resume) == 200

        assert not vault.signed_in(issued["access_token"])
        assert not vault.refreshes(issued["refresh_token"])
        assert kept.works()
        assert not revoked.works()
        assert grant.works()
        assert len(vault.closures()) == 1

    def test_signs_nobody_out_when_rolled_back(
        self, vault: Vault, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        issued = vault.sign_in()
        credentials = [issue(vault, vault.admin) for issue in HANDED_OUT]
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        before = _stored_access(vault)

        def fail(_source: Path) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as broken:
            broken.setattr(backup_snapshot, "restore_database_from_path", fail)
            assert vault.restore(backup.id) == 500

        assert _stored_access(vault) == before
        assert vault.signed_in(issued["access_token"])
        assert all(credential.works() for credential in credentials)
        assert grant.works()
        assert vault.closures() == []


class TestCloseRestoredAccess:
    def test_records_counts_without_a_secret(
        self, vault: Vault, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        session_tokens = vault.sign_in()
        credentials = [issue(vault, vault.admin) for issue in HANDED_OUT]
        grant = _mcp_grant(vault)
        backup = creation.create_backup()
        for credential in credentials[1:]:
            credential.revoke(vault.admin)

        assert vault.restore(backup.id) == 200

        assert vault.closures() == [
            {
                "accounts_signed_out": 2,
                "refresh_tokens": 1,
                "one_time_codes": 1,
                "api_keys_kept": 1,
                "api_keys_revoked": 1,
                "browser_devices_kept": 0,
                "browser_devices_revoked": 1,
                "share_links_kept": 0,
                "share_links_revoked": 2,
                "mcp_grants_kept": 1,
                "mcp_grants_revoked": 0,
                "telegram_chats_kept": 0,
                "telegram_chats_revoked": 0,
                "bed_labels_kept": 0,
                "bed_labels_revoked": 1,
            }
        ]
        with vault.env.new_session() as session:
            audited = "".join(row.diff_json for row in session.exec(select(AuditLog)))
        for secret in (
            session_tokens["access_token"],
            session_tokens["refresh_token"],
            grant.access,
            grant.refresh,
            *(credential.secret for credential in credentials),
        ):
            assert secret not in caplog.text
            assert secret not in audited

    def test_closes_the_access_of_an_older_archive(self, vault: Vault) -> None:
        kept, revoked = (_account_key(vault, vault.admin) for _ in range(2))
        issued = vault.sign_in()
        backup = creation.create_backup()
        archive_from_revision(vault.env, backup, BEFORE_MCP_GRANTS)
        revoked.revoke(vault.admin)

        assert vault.restore(backup.id) == 200

        assert not vault.signed_in(issued["access_token"])
        assert not vault.refreshes(issued["refresh_token"])
        assert kept.works()
        assert not revoked.works()

    def test_revokes_every_key_past_one_batch(self, vault: Vault) -> None:
        with vault.env.new_session() as session:
            admin = session.exec(select(User).where(User.username == ADMIN)).one()
            assert admin.id is not None
            session.add_all(
                ApiKey(
                    user_id=admin.id, name=str(n), key_hash=f"{n:064}", prefix="psk_"
                )
                for n in range(501)
            )
            session.commit()
        backup = creation.create_backup()
        _forget_everything_issued(vault)

        assert vault.restore(backup.id) == 200

        (closure,) = vault.closures()
        assert closure["api_keys_revoked"] == 501
        listed = vault.client().get("/api/v1/auth/api-keys", headers=vault.headers())
        assert _ok(listed) == []
