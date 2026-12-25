"""One bounded caption lease at a time; no originals, prompts or partial text persist.

Each attempt at a caption is a ``search.caption`` Job (the caption's
``job_id``): ``work_on`` does that attempt and returns its outcome, which the
Job records. The row lease still fences publication by a superseded attempt.
"""

import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from io import BytesIO

from PIL import Image
from printstash_core.inference import EmbeddingError, InferenceContext
from printstash_core.inference.chat import ChatInput
from printstash_core.search.passages import SearchSubject, SubjectType
from printstash_core.search.visual_inputs import VisualRecipe
from sqlalchemy import or_, update
from sqlmodel import col, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import File, Model, SubjectCaption, SystemConfig, User
from app.modules.inference.configuration import chat_provider
from app.modules.search import caption_source, captions
from app.modules.search.passages import sync_subject
from app.modules.search.visual_index import render
from app.modules.search.visual_sources import eligible


@dataclass(frozen=True)
class CaptionOutcome:
    """How one attempt ended: an ``error`` fails its Job, ``retry`` if it may."""

    error: str | None = None
    retry: bool = False
    result: dict = field(default_factory=dict)


def render_image(sessions, file, context):
    # Uses the existing bounded media recipe and containment, without requiring
    # an embedding model. The all-zero encoder identity is never stored as a Space.
    views = render(
        sessions,
        file,
        VisualRecipe("0" * 64, caption_source.RENDER_SIZE, "thumbnail"),
        context,
    )
    frame = views.thumbnail
    if frame is None:
        raise EmbeddingError("caption_preview_unavailable")
    image = Image.frombytes("RGB", (frame.width, frame.height), frame.rgb)
    encoded = BytesIO()
    image.save(encoded, format="JPEG", quality=caption_source.JPEG_QUALITY)
    return encoded.getvalue()


def _owed_files(session, provider, limit):
    """Sources whose Model has no generated caption, or a stale one."""
    return session.exec(
        select(File)
        .outerjoin(SubjectCaption, col(SubjectCaption.model_id) == col(File.model_id))
        .where(
            col(File.id).in_(eligible(session)),
            or_(
                col(SubjectCaption.id).is_(None),
                (col(SubjectCaption.state) == "generated")
                & or_(
                    col(SubjectCaption.input_hash) != col(File.sha256),
                    col(SubjectCaption.source_file_id) != col(File.id),
                    col(SubjectCaption.provider_identity) != provider.config_hash,
                    col(SubjectCaption.recipe) != caption_source.RECIPE,
                ),
            ),
        )
        .order_by(col(File.id))
        .limit(limit)
    ).all()


def owed(session) -> bool:
    """Whether ``sweep`` would queue anything (read-only)."""
    provider, _ = captions.endpoint(session)
    return provider is not None and bool(_owed_files(session, provider, 1))


def sweep(session):
    provider, _ = captions.endpoint(session)
    if provider is None:
        return 0
    files = _owed_files(session, provider, 8)
    config = session.get(SystemConfig, 1)
    for file in files:
        subject = SearchSubject(SubjectType.MODEL, file.model_id)
        session.exec(
            select(Model).where(Model.id == file.model_id).with_for_update()
        ).one()
        row = captions.lookup(session, subject, lock=True)
        if row and row.state != "generated":
            continue
        row = row or captions.new(subject)
        captions.queue(
            session,
            row,
            file,
            provider,
            actor_id=config.ai_search_configured_by if config else None,
        )
        sync_subject(session, subject)
    return len(files)


def withdraw(session, caption_id: int) -> None:
    """Cancel a caption's attempt: it stops being due until something re-queues it.

    Runs in the caller's transaction (a Job's cancel hook), which commits it.
    A caption a person wrote, or one already settled, is left alone.
    """
    session.exec(
        update(SubjectCaption)
        .where(
            col(SubjectCaption.id) == caption_id,
            col(SubjectCaption.state) == "generated",
            col(SubjectCaption.phase).in_(("pending", "running")),
        )
        .values(
            phase="failed",
            error_code="caption_cancelled",
            lease_token=None,
            lease_expires_at=None,
        )
    )


class CaptionProcessor:
    def __init__(
        self, sessions, *, provider_factory=chat_provider, image_renderer=render_image
    ):
        self.sessions, self.provider_factory, self.image_renderer = (
            sessions,
            provider_factory,
            image_renderer,
        )

    @staticmethod
    def _expire(session) -> None:
        """Fail captions whose last allowed attempt died without an outcome."""
        expired = session.exec(
            select(SubjectCaption)
            .where(
                SubjectCaption.phase == "running",
                SubjectCaption.attempts >= 3,
                col(SubjectCaption.lease_expires_at) < utcnow(),
            )
            .order_by(col(SubjectCaption.id))
            .limit(8)
            .with_for_update(skip_locked=True)
        ).all()
        for item in expired:
            item.phase, item.error_code = "failed", "caption_attempts_exhausted"
            item.lease_token, item.lease_expires_at = None, None
            session.add(item)
        if expired:
            session.commit()

    @staticmethod
    def _due(now):
        return (
            SubjectCaption.state == "generated",
            SubjectCaption.attempts < 3,
            or_(
                col(SubjectCaption.phase) == "pending",
                (col(SubjectCaption.phase) == "running")
                & (col(SubjectCaption.lease_expires_at) < now),
            ),
            or_(
                col(SubjectCaption.retry_after).is_(None),
                col(SubjectCaption.retry_after) <= now,
            ),
        )

    def work_one(self) -> bool:
        """Queue what is owed, then attempt the next due caption."""
        with self.sessions.scoped_session() as session:
            self._expire(session)
            provider, _ = captions.endpoint(session)
            if provider is None:
                return False
            sweep(session)
            session.commit()
            caption_id = session.exec(
                select(SubjectCaption.id)
                .where(*self._due(utcnow()))
                .order_by(col(SubjectCaption.id))
                .limit(1)
            ).first()
        if caption_id is None:
            return False
        self.work_on(caption_id)
        return True

    def work_on(self, caption_id: int, *, job_id: str | None = None) -> CaptionOutcome:
        """Attempt one caption; ``job_id`` is the Job this attempt reports to."""
        with self.sessions.scoped_session() as session:
            self._expire(session)
            provider, _ = captions.endpoint(session)
            if provider is None:
                return CaptionOutcome(error="caption_endpoint_unavailable", retry=True)
            now = utcnow()
            row = session.exec(
                select(SubjectCaption)
                .where(SubjectCaption.id == caption_id, *self._due(now))
                .with_for_update(skip_locked=True)
            ).first()
            if row is None:
                # Settled, changed by a person, or not due yet: nothing to do.
                session.commit()
                return CaptionOutcome(result={"skipped": True})
            token = secrets.token_hex(16)
            claimed = session.exec(
                update(SubjectCaption)
                .execution_options(synchronize_session="fetch")
                .where(
                    col(SubjectCaption.id) == row.id,
                    col(SubjectCaption.version_token) == row.version_token,
                    or_(
                        col(SubjectCaption.phase) == "pending",
                        col(SubjectCaption.lease_expires_at) < now,
                    ),
                )
                .values(
                    phase="running",
                    lease_token=token,
                    lease_expires_at=now + timedelta(seconds=180),
                    attempts=SubjectCaption.attempts + 1,
                )
            )
            if claimed.rowcount != 1:
                session.rollback()
                return CaptionOutcome(result={"skipped": True})
            if job_id is not None:
                row.job_id = job_id
            session.add(row)
            session.flush()
            id, version, input_hash = row.id, row.version_token, row.input_hash
            subject = SearchSubject(SubjectType(row.subject_type), row.subject_id)
            file = caption_source.source(session, subject)
            if (
                file is None
                or file.id != row.source_file_id
                or file.sha256 != input_hash
            ):
                row.phase, row.error_code = "failed", "caption_source_changed"
                row.lease_token, row.lease_expires_at = None, None
                session.add(row)
                session.commit()
                return CaptionOutcome(error="caption_source_changed")
            endpoint_id = row.endpoint_id
            session.expunge(file)
            session.commit()
        error = None
        text = None
        try:
            context = InferenceContext.bounded(120, priority="background")
            with self.sessions.scoped_session() as session:
                provider_instance = self.provider_factory(session, endpoint_id)
            image = self.image_renderer(self.sessions, file, context)
            # Recheck consent and human changes after potentially slow rendering,
            # immediately before any image leaves the instance.
            with self.sessions.scoped_session() as session:
                if not self._current(session, subject, id, version, input_hash, token):
                    self._cancel(session, id, version, token)
                    return CaptionOutcome(result={"cancelled": True})
            result = provider_instance.complete(
                ChatInput(
                    caption_source.INSTRUCTION,
                    "Describe this object.",
                    caption_source.CAPTION_SCHEMA,
                    image_jpegs=(image,),
                    max_output_tokens=512,
                ),
                context=context,
            )
            value = result.value
            if (
                not isinstance(value, dict)
                or set(value) != {"caption"}
                or not isinstance(value["caption"], str)
                or len(value["caption"]) > 2048
                or not value["caption"].strip()
            ):
                raise EmbeddingError("caption_output_invalid")
            text = value["caption"].strip()
            context.remaining()
        except EmbeddingError as exc:
            error = exc.code
        except Exception:
            error = "caption_generation_failed"
        with self.sessions.scoped_session() as session:
            row = self._current(session, subject, id, version, input_hash, token)
            if row is None:
                self._cancel(session, id, version, token)
                return CaptionOutcome(result={"cancelled": True})
            # CAS covers SQLite and the last race after a visibility/source check.
            values = {
                "phase": "ready"
                if error is None
                else "failed"
                if row.attempts >= 3
                else "pending",
                "text": text if error is None else "",
                "error_code": error,
                "lease_token": None,
                "lease_expires_at": None,
                "updated_at": utcnow(),
                "retry_after": utcnow() + timedelta(seconds=30 * row.attempts)
                if error
                else None,
            }
            changed = session.exec(
                update(SubjectCaption)
                .execution_options(synchronize_session="fetch")
                .where(
                    col(SubjectCaption.id) == id,
                    col(SubjectCaption.version_token) == version,
                    col(SubjectCaption.lease_token) == token,
                    col(SubjectCaption.state) == "generated",
                    select(File.id)
                    .where(
                        File.id == row.source_file_id,
                        File.sha256 == input_hash,
                        col(File.id).in_(eligible(session)),
                    )
                    .exists(),
                )
                .values(**values)
            )
            if changed.rowcount != 1:
                session.rollback()
                return CaptionOutcome(result={"cancelled": True})
            sync_subject(session, subject)
            exhausted = row.attempts >= 3
            session.commit()
        if error is None:
            return CaptionOutcome(result={"state": "ready"})
        # Not exhausted: the caption is pending again, due after its backoff,
        # and its next attempt is a new Job.
        return CaptionOutcome(error=error, retry=not exhausted)

    def _cancel(self, session, id, version, token):
        session.exec(
            update(SubjectCaption)
            .where(
                col(SubjectCaption.id) == id,
                col(SubjectCaption.version_token) == version,
                col(SubjectCaption.lease_token) == token,
                col(SubjectCaption.state) == "generated",
            )
            .values(
                phase="failed",
                error_code="caption_cancelled",
                lease_token=None,
                lease_expires_at=None,
            )
        )
        session.commit()

    def _current(self, session, subject, id, version, input_hash, token):
        owner = session.exec(
            select(captions.OWNERS[subject.subject_type])
            .where(captions.OWNERS[subject.subject_type].id == subject.subject_id)
            .with_for_update()
        ).first()
        row = captions.lookup(session, subject, lock=True)
        provider, _ = captions.endpoint(session)
        file = caption_source.source(session, subject)
        if (
            owner is None
            or row is None
            or row.id != id
            or row.state != "generated"
            or row.version_token != version
            or row.lease_token != token
            or row.input_hash != input_hash
            or provider is None
            or provider.config_hash != row.provider_identity
            or row.recipe != caption_source.RECIPE
            or file is None
            or file.id != row.source_file_id
            or file.sha256 != input_hash
        ):
            return None
        if row.actor_id is not None:
            actor = session.get(User, row.actor_id)
            if actor is None or not actor.is_active:
                return None
            try:
                captions.require(session, actor, subject, edit=True)
            except OperationError:
                return None
        return row
