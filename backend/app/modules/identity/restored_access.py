"""Decide who and what may still get in after a backup replaces the database.

A backup holds the credentials of the day it was taken. Sessions and one-time
codes end with the restore. An API key, a paired browser, a share link or an MCP
grant survives only if it still worked in the database being replaced, because
nothing in the backup can tell that it was revoked since. The same goes for a linked
Telegram chat, which controls printers, and for the bed label of a printer. The
reasoning is in docs/adr/0007-restored-access.md.
"""

import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import batched

from sqlalchemy import delete, update
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ApiKey,
    BedLabelAccess,
    BedPhotoAccess,
    BrowserDevice,
    BrowserPairingCode,
    Collection,
    InsightSubscription,
    Model,
    NotificationChannel,
    NotificationDelivery,
    Printer,
    PrinterBedLabel,
    ProviderOAuthState,
    RefreshToken,
    ShareLink,
    TelegramButton,
    TelegramChat,
    TelegramPairing,
    User,
    WebSocketTicket,
)
from app.db.scopes import live
from app.modules.identity import mcp_oauth

_FIRST_RESTORED_GENERATION = 2**30
_SIGN_OUTS_BEFORE_OVERFLOW = 2**20
_LAST_RESTORED_GENERATION = 2**31 - 1 - _SIGN_OUTS_BEFORE_OVERFLOW
_BATCH = 500


@dataclass(frozen=True)
class UsableCredentials:
    """What works in a database: digests of credentials and usable MCP grants."""

    api_keys: frozenset[str]
    browser_devices: frozenset[str]
    share_links: frozenset[str]
    mcp_grants: mcp_oauth.LiveGrants
    telegram_chats: frozenset[tuple[int, int, str | None]]
    bed_labels: Mapping[str, tuple[BedLabelAccess, BedPhotoAccess]]


@dataclass(frozen=True)
class ClosedAccess:
    """How many credentials a restore ended or kept. Counts only, for the audit."""

    accounts_signed_out: int
    refresh_tokens: int
    one_time_codes: int
    api_keys_kept: int
    api_keys_revoked: int
    browser_devices_kept: int
    browser_devices_revoked: int
    share_links_kept: int
    share_links_revoked: int
    mcp_grants_kept: int
    mcp_grants_revoked: int
    telegram_chats_kept: int
    telegram_chats_revoked: int
    bed_labels_kept: int
    bed_labels_revoked: int


def read_live(session: Session) -> UsableCredentials:
    """Read what the database about to be replaced would still accept."""
    active_owner = (col(User.is_active).is_(True), live(User))
    return UsableCredentials(
        api_keys=frozenset(
            session.exec(
                select(ApiKey.key_hash)
                .join(User, col(User.id) == col(ApiKey.user_id))
                .where(col(ApiKey.revoked_at).is_(None), *active_owner)
            )
        ),
        browser_devices=frozenset(
            session.exec(
                select(BrowserDevice.credential_hash)
                .join(User, col(User.id) == col(BrowserDevice.user_id))
                .where(col(BrowserDevice.revoked_at).is_(None), *active_owner)
            )
        ),
        share_links=frozenset(
            session.exec(
                select(ShareLink.token_hash)
                .outerjoin(Model, col(Model.id) == col(ShareLink.model_id))
                .outerjoin(
                    Collection, col(Collection.id) == col(ShareLink.collection_id)
                )
                .where(
                    col(ShareLink.revoked_at).is_(None),
                    (col(Model.id).is_not(None) & live(Model))
                    | (col(Collection.id).is_not(None) & live(Collection)),
                )
            )
        ),
        mcp_grants=mcp_oauth.live_grants(session),
        telegram_chats=frozenset(
            (chat.bot_id, chat.chat_id, username)
            for chat, username in _linked_chats(session)
        ),
        bed_labels={
            digest: (BedLabelAccess(access), BedPhotoAccess(photos))
            for digest, access, photos in session.exec(
                select(
                    PrinterBedLabel.token_hash,
                    PrinterBedLabel.access,
                    PrinterBedLabel.photo_access,
                )
                .join(Printer, col(Printer.id) == col(PrinterBedLabel.printer_id))
                .where(live(Printer))
            )
        },
    )


def close(session: Session, replaced: UsableCredentials) -> ClosedAccess:
    """End restored access that ``replaced`` does not vouch for. Repeatable.

    The caller owns the transaction, on the restored database.
    """
    generation = _new_generation()
    accounts = session.exec(update(User).values(auth_version=generation)).rowcount
    refresh_tokens = session.exec(
        update(RefreshToken)
        .where(col(RefreshToken.revoked).is_(False))
        .values(revoked=True, revoked_at=utcnow())
    ).rowcount
    one_time_codes = mcp_oauth.drop_pending_authorizations(session) + sum(
        session.exec(delete(table)).rowcount
        for table in (
            WebSocketTicket,
            BrowserPairingCode,
            ProviderOAuthState,
            TelegramPairing,
        )
    )
    session.exec(delete(TelegramButton))
    api_keys = _revoke_unknown(session, ApiKey, ApiKey.key_hash, replaced.api_keys)
    devices = _revoke_unknown(
        session,
        BrowserDevice,
        BrowserDevice.credential_hash,
        replaced.browser_devices,
    )
    shares = _revoke_unknown(
        session, ShareLink, ShareLink.token_hash, replaced.share_links
    )
    grants = mcp_oauth.carry_over_grants(session, replaced.mcp_grants, generation)
    chats = _unlink_unknown_chats(session, replaced.telegram_chats)
    labels = _close_bed_labels(session, replaced.bed_labels)
    return ClosedAccess(
        accounts_signed_out=accounts,
        refresh_tokens=refresh_tokens,
        one_time_codes=one_time_codes,
        api_keys_kept=api_keys.kept,
        api_keys_revoked=api_keys.revoked,
        browser_devices_kept=devices.kept,
        browser_devices_revoked=devices.revoked,
        share_links_kept=shares.kept,
        share_links_revoked=shares.revoked,
        mcp_grants_kept=grants.kept,
        mcp_grants_revoked=grants.revoked,
        telegram_chats_kept=chats.kept,
        telegram_chats_revoked=chats.revoked,
        bed_labels_kept=labels.kept,
        bed_labels_revoked=labels.revoked,
    )


def _linked_chats(session: Session) -> list[tuple[TelegramChat, str | None]]:
    """The chats that work, and whose they are. A group is nobody's."""
    return [
        (chat, None if user is None else user.username)
        for chat, user in session.exec(
            select(TelegramChat, User).outerjoin(
                User, col(User.id) == col(TelegramChat.user_id)
            )
        )
        if user is None or (user.is_active and user.deleted_at is None)
    ]


def _unlink_unknown_chats(
    session: Session, known: frozenset[tuple[int, int, str | None]]
) -> mcp_oauth.Survivors:
    kept = {
        chat.id
        for chat, username in _linked_chats(session)
        if (chat.bot_id, chat.chat_id, username) in known
    }
    unknown = [
        chat for chat in session.exec(select(TelegramChat)) if chat.id not in kept
    ]
    channels = [chat.channel_id for chat in unknown]
    for chat in unknown:
        session.delete(chat)
    session.flush()
    for ids in batched(channels, _BATCH, strict=False):
        for table in (NotificationDelivery, InsightSubscription):
            session.exec(delete(table).where(col(table.channel_id).in_(ids)))
        session.exec(
            delete(NotificationChannel).where(col(NotificationChannel.id).in_(ids))
        )
    return mcp_oauth.Survivors(kept=len(kept), revoked=len(unknown))


def _close_bed_labels(
    session: Session, known: Mapping[str, tuple[BedLabelAccess, BedPhotoAccess]]
) -> mcp_oauth.Survivors:
    """Drop the unknown ones. Who may use the others is what was last decided."""
    labels = session.exec(select(PrinterBedLabel.token_hash)).all()
    unknown = [digest for digest in labels if digest not in known]
    for digests in batched(unknown, _BATCH, strict=False):
        session.exec(
            delete(PrinterBedLabel).where(col(PrinterBedLabel.token_hash).in_(digests))
        )
    for digest in set(labels) - set(unknown):
        session.exec(
            update(PrinterBedLabel)
            .where(col(PrinterBedLabel.token_hash) == digest)
            .values(access=known[digest][0], photo_access=known[digest][1])
        )
    return mcp_oauth.Survivors(kept=len(labels) - len(unknown), revoked=len(unknown))


def _new_generation() -> int:
    """A session generation no earlier session can have been issued under.

    Signing out counts up from zero, so ordinary generations stay far below this
    range, and a random start keeps two restores apart.
    """
    return _FIRST_RESTORED_GENERATION + secrets.randbelow(
        _LAST_RESTORED_GENERATION - _FIRST_RESTORED_GENERATION
    )


def _revoke_unknown(
    session: Session,
    table: type[ApiKey] | type[BrowserDevice] | type[ShareLink],
    digest: str,
    known: frozenset[str],
) -> mcp_oauth.Survivors:
    unrevoked = session.exec(
        select(table.id, digest).where(col(table.revoked_at).is_(None))
    ).all()
    unknown = [row_id for row_id, stored in unrevoked if stored not in known]
    now = utcnow()
    for ids in batched(unknown, _BATCH, strict=False):
        session.exec(update(table).where(col(table.id).in_(ids)).values(revoked_at=now))
    return mcp_oauth.Survivors(kept=len(unrevoked) - len(unknown), revoked=len(unknown))
