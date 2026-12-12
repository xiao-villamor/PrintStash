"""One sliding window per operation and client across APIs."""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import timedelta
from tempfile import NamedTemporaryFile

from sqlalchemy import delete, func, text
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.core.time import utcnow
from app.core.topology import try_lease
from app.db.models import AuthAdmission
from app.db.session import get_session_factory
from app.db.transactions import begin_write


def admit(operation: str, client: str, limit: int, seconds: float) -> bool:
    digest = hashlib.sha256(f"{operation}:{client}".encode()).digest()
    bucket = digest.hex()
    with get_session_factory().scoped_session() as session:
        # Serialize only this bucket. Read the database clock after waiting
        # so different hosts agree on when an admission leaves the window.
        if session.get_bind().dialect.name == "postgresql":
            session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": int.from_bytes(digest[:8], signed=True)},
            )
            now = session.execute(
                text("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
            ).scalar_one()
        else:
            begin_write(session, immediate=True)
            now = utcnow()
        live = session.exec(
            select(func.count())
            .select_from(AuthAdmission)
            .where(
                col(AuthAdmission.bucket) == bucket,
                col(AuthAdmission.expires_at) > now,
            )
        ).one()
        if live >= limit:
            return False
        expired = (
            select(AuthAdmission.id)
            .where(col(AuthAdmission.expires_at) <= now)
            .order_by(col(AuthAdmission.expires_at))
            .limit(64)
            .with_for_update(skip_locked=True)
        )
        session.execute(
            delete(AuthAdmission)
            .where(col(AuthAdmission.id).in_(expired))
            .execution_options(synchronize_session=False)
        )
        session.add(
            AuthAdmission(bucket=bucket, expires_at=now + timedelta(seconds=seconds))
        )
        session.commit()
        return True


def admit_recovery_login(client: str, limit: int, seconds: float) -> bool:
    """The database must stay read-only during recovery.

    Lock a stable inode across the read and atomic replacement. A busy lock
    refuses this attempt. Only hashed client identifiers reach the volume.
    """
    lease = try_lease("recovery-login")
    if lease is None:
        return False
    with lease:
        directory = settings.staging_dir
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ".recovery-login.json"
        try:
            hits = json.loads(path.read_bytes())
        except FileNotFoundError:
            hits = {}
        window = RateLimiter(limit, seconds, hits=hits)
        if not window.check(
            hashlib.sha256(client.encode()).hexdigest(), now=time.time()
        ):
            return False
        with NamedTemporaryFile(
            mode="w", dir=directory, delete_on_close=False
        ) as pending:
            json.dump(window.snapshot(), pending)
            pending.flush()
            os.fsync(pending.fileno())
            os.replace(pending.name, path)
        return True


def serialize_account_changes(session: Session) -> None:
    """Hold the last-administrator check through commit, including across hosts."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(72816409533)"))
    else:
        begin_write(session, immediate=True)
    # Authentication may already have loaded the target before the wait.
    session.expire_all()
