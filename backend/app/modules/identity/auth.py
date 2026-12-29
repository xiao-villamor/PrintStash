from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, col, delete, select, update

from app.core.config import settings
from app.core.logging import get_logger
from app.core.opaque_tokens import token_digest
from app.core.time import ensure_utc, utcnow
from app.db.models import ApiKey, ApiKeyAccess, LibraryRevision, RefreshToken, User
from app.db.session import get_session_factory

logger = get_logger(__name__)
_PASSWORD_HASH = PasswordHash((Argon2Hasher(), BcryptHasher()))
_BCRYPT_HASHER = BcryptHasher()


def hash_password(password: str) -> str:
    """Hash new credentials with the current Argon2 policy."""
    return _PASSWORD_HASH.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a credential without allowing malformed hashes to escape."""
    try:
        if hashed.startswith("$2"):
            # Existing bcrypt credentials used bcrypt's historical 72-byte
            # input. Keep that behavior only while validating a legacy hash.
            return _BCRYPT_HASHER.verify(plain.encode("utf-8")[:72], hashed)
        return _PASSWORD_HASH.verify(plain, hashed)
    except PwdlibError, TypeError, ValueError:
        return False


def _verify_password_and_update(plain: str, hashed: str) -> tuple[bool, str | None]:
    if hashed.startswith("$2"):
        if not verify_password(plain, hashed):
            return False, None
        # Hash the original password, never its legacy-truncated byte string.
        return True, hash_password(plain)
    try:
        return _PASSWORD_HASH.verify_and_update(plain, hashed)
    except PwdlibError, TypeError, ValueError:
        return False, None


def create_access_token(
    user_id: int,
    username: str,
    scope: str,
    expires_delta: timedelta | None = None,
    auth_version: int = 0,
) -> str:
    expire = datetime.now(timezone.utc) + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.access_token_expire_minutes)
    )
    token_id = secrets.token_hex(16)
    payload = {
        "sub": str(user_id),
        "username": username,
        "scope": scope,
        "auth_version": auth_version,
        "jti": token_id,
        "exp": expire,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def verify_access_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(
            token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
        )
        return payload
    except InvalidTokenError as exc:
        logger.debug("jwt verification failed: %s", exc)
        return None


def _database_epoch(session: Session) -> str:
    return session.exec(
        select(LibraryRevision.epoch).where(LibraryRevision.id == 1)
    ).one()


def create_file_download_token(
    session: Session, file_id: int, *, report_digest: str | None = None
) -> str:
    """Mint a short-lived, file-scoped token for "Open in slicer" downloads.

    An external slicer process opens the download URL with no Authorization
    header, so it can't use a normal access token. This token is a bearer
    capability for *one* file, narrowly scoped and short-lived. It names the
    database it was issued from: a restore renews that epoch, and may give the
    same file id to another file.
    """
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.slicer_download_token_expire_minutes
    )
    payload = {
        "scope": "file_download",
        "report_digest": report_digest,
        "file_id": int(file_id),
        "database_epoch": _database_epoch(session),
        "exp": expire,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def verify_file_download_token(
    session: Session, token: str, file_id: int, *, report_digest: str | None = None
) -> bool:
    """True iff *token* is a valid, unexpired download token for *file_id*."""
    payload = verify_access_token(token)
    if not payload:
        return False
    if payload.get("scope") != "file_download":
        return False
    if payload.get("database_epoch") != _database_epoch(session):
        return False
    return payload.get("file_id") == int(file_id) and (
        report_digest is None or payload.get("report_digest") == report_digest
    )


def create_refresh_token(
    session: Session,
    user_id: int,
    minutes: int = 60 * 24 * 14,
    *,
    commit: bool = True,
) -> str:
    raw_token = secrets.token_urlsafe(48)
    expires_at = utcnow() + timedelta(minutes=minutes)
    record = RefreshToken(
        user_id=user_id,
        token_hash=token_digest(raw_token),
        expires_at=expires_at,
        revoked=False,
    )
    session.add(record)
    if commit:
        session.commit()
    return raw_token


def rotate_refresh_token(
    session: Session, raw_token: str, *, commit: bool = True
) -> Optional[int]:
    """Atomically consume one live refresh token.

    A conditional UPDATE is the compare-and-swap boundary: concurrent callers
    cannot both transition the same row from live to revoked.
    """
    now = utcnow()
    record = session.exec(
        update(RefreshToken)
        .where(
            col(RefreshToken.token_hash) == token_digest(raw_token),
            col(RefreshToken.revoked) == False,  # noqa: E712
            col(RefreshToken.expires_at) > now,
        )
        .values(revoked=True, revoked_at=now)
        .returning(col(RefreshToken.user_id))
    ).first()
    if record is None:
        return None
    if commit:
        session.commit()
    return int(record[0])


def revoke_refresh_token(session: Session, raw_token: str) -> bool:
    token_hash = token_digest(raw_token)
    record = session.exec(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    ).first()
    if record is None:
        return False
    if not record.revoked:
        record.revoked = True
        record.revoked_at = utcnow()
        session.add(record)
        session.commit()
    return True


def revoke_all_refresh_tokens(session: Session, user_id: int) -> None:
    records = session.exec(
        select(RefreshToken).where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked == False,  # noqa: E712
        )
    ).all()
    now = utcnow()
    for record in records:
        record.revoked = True
        record.revoked_at = now
        session.add(record)
    session.commit()


def invalidate_user_sessions(session: Session, user: User) -> None:
    """Stage durable invalidation of every access and refresh session.

    The caller owns the transaction so a credential or account-state change
    and its session invalidation can never be committed separately.
    """
    if user.id is None:
        raise ValueError("cannot invalidate sessions for an unpersisted user")
    now = utcnow()
    # The request may have authenticated before another login or logout
    # committed. Increment the stored version, never a stale Python value.
    version = session.execute(
        update(User)
        .where(col(User.id) == user.id)
        .values(auth_version=col(User.auth_version) + 1)
        .returning(col(User.auth_version))
        .execution_options(synchronize_session=False)
    ).scalar_one()
    set_committed_value(user, "auth_version", version)
    session.exec(
        update(RefreshToken)
        .where(
            col(RefreshToken.user_id) == user.id,
            col(RefreshToken.revoked) == False,  # noqa: E712
        )
        .values(revoked=True, revoked_at=now)
    )


def prune_expired_refresh_tokens(*, batch_size: int = 1000) -> int:
    """Delete at most one bounded batch of expired refresh-token rows."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    with get_session_factory().scoped_session() as session:
        expired_ids = list(
            session.exec(
                select(RefreshToken.id)
                .where(RefreshToken.expires_at <= utcnow())
                .order_by(col(RefreshToken.expires_at))
                .limit(batch_size)
            )
        )
        if not expired_ids:
            return 0
        result = session.exec(
            delete(RefreshToken).where(RefreshToken.id.in_(expired_ids))  # type: ignore[union-attr]
        )
        session.commit()
        return int(result.rowcount or 0)


def get_user_by_username(session: Session, username: str) -> Optional[User]:
    statement = select(User).where(User.username == username)
    return session.exec(statement).first()


def get_user_by_id(session: Session, user_id: int) -> Optional[User]:
    return session.get(User, user_id)


@dataclass(frozen=True)
class SessionIdentity:
    """The account a credential names and the login generation it belongs to."""

    user_id: int
    auth_version: int


def resolve_session(session: Session, identity: SessionIdentity) -> User | None:
    """The account, while it is active and *identity*'s generation is current.

    ``invalidate_user_sessions`` retires every generation issued before it.
    """
    user = get_user_by_id(session, identity.user_id)
    if user is None or not user.is_active or user.auth_version != identity.auth_version:
        return None
    return user


def authenticate_user(
    session: Session,
    username: str,
    password: str,
    *,
    persist_password_upgrade: bool = True,
) -> Optional[User]:
    user = get_user_by_username(session, username)
    if not user or not user.is_active:
        logger.info("login failed: user=%s not found or inactive", username)
        return None
    if user.oidc_managed:
        logger.info("local login rejected for oidc-managed user: user=%s", username)
        return None
    valid, updated_hash = _verify_password_and_update(password, user.hashed_password)
    if not valid:
        logger.info("login failed: user=%s bad password", username)
        return None
    if updated_hash is not None and persist_password_upgrade:
        user.hashed_password = updated_hash
        session.add(user)
        # The credential upgrade must be durable before a token can be issued.
        session.commit()
        session.refresh(user)
    logger.info("login success: user=%s", username)
    return user


SCOPED_API_KEY_PREFIX = "psm_"


def api_key_is_active(record: ApiKey) -> bool:
    return record.revoked_at is None and (
        record.expires_at is None or ensure_utc(record.expires_at) > utcnow()
    )


def create_api_key(
    session: Session,
    user_id: int,
    name: str,
    *,
    access: ApiKeyAccess = ApiKeyAccess.ACCOUNT,
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    prefix = "psk_" if access == ApiKeyAccess.ACCOUNT else SCOPED_API_KEY_PREFIX
    raw_key = prefix + secrets.token_urlsafe(32)
    record = ApiKey(
        user_id=user_id,
        name=name,
        key_hash=token_digest(raw_key),
        prefix=raw_key[:12],
        access=access,
        expires_at=ensure_utc(expires_at).replace(tzinfo=None)
        if expires_at is not None
        else None,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record, raw_key


def list_active_api_keys(session: Session, user_id: int) -> list[ApiKey]:
    return list(
        session.exec(
            select(ApiKey)
            .where(ApiKey.user_id == user_id)
            .where(col(ApiKey.revoked_at).is_(None))
            .order_by(col(ApiKey.created_at).desc())
        )
    )


def revoke_api_key(session: Session, user_id: int, key_id: int) -> bool:
    record = session.get(ApiKey, key_id)
    if record is None or record.user_id != user_id:
        return False
    if record.revoked_at is None:
        record.revoked_at = utcnow()
        session.add(record)
        session.commit()
    return True


def authenticate_account_api_key(
    session: Session,
    username: str,
    api_key: str,
    *,
    persist_usage: bool = True,
) -> tuple[User, ApiKey] | None:
    user = get_user_by_username(session, username)
    if not user or not user.is_active:
        logger.info("api key login failed: user=%s not found or inactive", username)
        return None
    record = session.exec(
        select(ApiKey)
        .where(ApiKey.user_id == user.id)
        .where(ApiKey.key_hash == token_digest(api_key))
        .where(ApiKey.access == ApiKeyAccess.ACCOUNT)
    ).first()
    if record is None or not api_key_is_active(record):
        logger.info("api key login failed: user=%s bad key", username)
        return None
    if persist_usage:
        record.last_used_at = utcnow()
        session.add(record)
        session.commit()
    logger.info("api key login success: user=%s", username)
    return user, record


def authenticate_api_key(
    session: Session, username: str, api_key: str, *, persist_usage: bool = True
) -> User | None:
    result = authenticate_account_api_key(
        session, username, api_key, persist_usage=persist_usage
    )
    return result[0] if result is not None else None


def find_api_key(session: Session, credential: str) -> ApiKey | None:
    """The key a client that sends no username means, whatever its access."""
    return session.exec(
        select(ApiKey).where(ApiKey.key_hash == token_digest(credential))
    ).first()


def find_scoped_api_key(session: Session, credential: str) -> ApiKey | None:
    return session.exec(
        select(ApiKey)
        .where(ApiKey.key_hash == token_digest(credential))
        .where(ApiKey.access != ApiKeyAccess.ACCOUNT)
    ).first()


def note_api_key_use(session: Session, record: ApiKey) -> None:
    now = utcnow().replace(tzinfo=None)
    cutoff = now - timedelta(minutes=5)
    previous = record.last_used_at
    if previous is not None and ensure_utc(previous).replace(tzinfo=None) >= cutoff:
        return
    session.exec(
        update(ApiKey)
        .where(col(ApiKey.id) == record.id)
        .where(col(ApiKey.revoked_at).is_(None))
        .values(last_used_at=now)
    )
    session.commit()
