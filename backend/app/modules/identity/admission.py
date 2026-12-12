"""One sliding window per authentication operation and client across APIs."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Literal

from sqlalchemy import delete, func, text
from sqlalchemy.engine import make_url
from sqlmodel import col, select

from app.core.config import settings
from app.db.models import AuthAdmission
from app.db.session import get_session_factory


def shared_window(operation: Literal["login", "refresh"]):
    if make_url(settings.db_url).get_backend_name() != "postgresql":
        return None

    def admit(client: str, limit: int, seconds: float) -> bool:
        digest = hashlib.sha256(f"{operation}:{client}".encode()).digest()
        bucket = digest.hex()
        with get_session_factory().scoped_session() as session:
            # Serialize only this bucket. Read the database clock after waiting
            # so different hosts agree on when an admission leaves the window.
            session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": int.from_bytes(digest[:8], signed=True)},
            )
            now = session.execute(
                text("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
            ).scalar_one()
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
                AuthAdmission(
                    bucket=bucket, expires_at=now + timedelta(seconds=seconds)
                )
            )
            session.commit()
            return True

    return admit
