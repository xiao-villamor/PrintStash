"""Successful audit comparisons, safe storage events, and conservative repairs."""

from __future__ import annotations

import hashlib
import json
import time

from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    File,
    Metadata,
    Model,
    NotificationEventType,
    VaultAuditEvent,
    VaultAuditFinding,
    VaultAuditFindingState,
    VaultAuditPolicy,
    VaultAuditRun,
    VaultAuditRunState,
)
from app.modules.administration.vault_audit_policy import SAFE_REPAIR_ACTIONS, next_slot
from app.modules.notifications.notifications import enqueue_storage_event
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)


class AutoRepairStopped(Exception):
    """The operator or policy window stopped repair after the audit result committed."""


def finding_details(row: VaultAuditFinding) -> dict[str, object] | None:
    """The finding's stored details, or ``None`` when the JSON is not an object.

    One damaged row must not stop a run's summary or the findings list, so
    callers mark it unreadable and keep going; repair refuses it.
    """
    try:
        value = json.loads(row.details_json)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        logger.error("vault audit finding %s has unreadable details", row.id)
        return None
    return value


def finding_identity(row: VaultAuditFinding) -> str:
    # Unreadable details identify the finding by its display reference.
    details = finding_details(row) or {}
    identity = next(
        (
            str(details[key])
            for key in (
                "resource_id",
                "ownership_id",
                "file_id",
                "model_id",
                "library_id",
                "job_id",
                "inbox_item_id",
                "deletion_intent_id",
            )
            if details.get(key) is not None
        ),
        row.resource_identifier,
    )
    return hashlib.sha256(
        f"{row.resource_type}:{identity}:{row.code}".encode()
    ).hexdigest()


def finding_snapshot(session: Session, run_id: int) -> dict[str, int]:
    ranks = {"info": 1, "warning": 2, "critical": 3}
    return {
        finding_identity(row): ranks[row.severity.value]
        for row in session.exec(
            select(VaultAuditFinding).where(VaultAuditFinding.run_id == run_id)
        ).all()
        if row.state != VaultAuditFindingState.RESOLVED
    }


def compare(previous: dict[str, int], current: dict[str, int]) -> dict[str, int]:
    return {
        "new": sum(key not in previous for key in current),
        "worsened": sum(
            key in previous and value > previous[key] for key, value in current.items()
        ),
        "unchanged": sum(
            key in previous and value == previous[key] for key, value in current.items()
        ),
        "improved": sum(
            key in previous and value < previous[key] for key, value in current.items()
        ),
        "resolved": sum(key not in current for key in previous),
    }


def record_event(
    session: Session,
    run: VaultAuditRun,
    event_type: NotificationEventType,
    summary: dict[str, int],
    *,
    phase: str = "result",
    regression_rank: int = 3,
) -> None:
    assert run.id is not None
    key = f"audit:{run.id}:{phase}:{event_type.value}"
    if (
        session.exec(
            select(VaultAuditEvent).where(VaultAuditEvent.dedup_key == key)
        ).first()
        is not None
    ):
        return
    session.add(
        VaultAuditEvent(
            run_id=run.id,
            dedup_key=key,
            event_type=event_type.value,
            summary_json=json.dumps(summary, sort_keys=True),
        )
    )
    policy = session.get(VaultAuditPolicy, run.mode.value)
    threshold = policy.notification_threshold if policy else "warning"
    from datetime import timedelta

    rank = {"off": 4, "critical": 3, "warning": 2, "info": 1}[threshold]
    regression = event_type == NotificationEventType.STORAGE_REGRESSION
    eligible = threshold != "off" and (not regression or regression_rank >= rank)
    # Durable evidence is never rate-limited. Delay deliveries to preserve every
    # new regression while spacing external sends across policy runs.
    deliveries = []
    if eligible:
        categories = sorted(
            {
                category(row.code)
                for row in session.exec(
                    select(VaultAuditFinding).where(VaultAuditFinding.run_id == run.id)
                ).all()
            }
        )
        deliveries = enqueue_storage_event(
            session,
            event_type,
            run_id=run.id,
            mode=run.mode.value,
            summary=summary,
            channel_ids=json.loads(policy.notification_channels_json)
            if policy
            else None,
            duration_s=max(
                0,
                (
                    ensure_utc(run.finished_at or utcnow())
                    - ensure_utc(run.started_at or run.created_at)
                ).total_seconds(),
            ),
            categories=categories,
        )
        if policy and deliveries:
            due = (
                max(
                    utcnow(),
                    ensure_utc(policy.last_notified_at)
                    + timedelta(minutes=policy.notification_cooldown_minutes),
                )
                if policy.last_notified_at
                else utcnow()
            )
            for delivery in deliveries:
                delivery.next_retry_at = due
            policy.last_notified_at = due
            session.add(policy)


def category(code: str) -> str:
    """Bounded operational categories, never resource identifiers or paths."""
    prefix = code.split("_", 1)[0]
    return (
        prefix
        if prefix
        in {
            "backup",
            "thumbnail",
            "metadata",
            "artifact",
            "revision",
            "database",
            "embedded",
            "external",
        }
        else "other"
    )


def record_terminal(session: Session, run: VaultAuditRun) -> None:
    """Caller persists terminal state and notification evidence atomically."""
    if run.trigger != "scheduled" or run.result_recorded:
        return
    event = {
        VaultAuditRunState.FAILED: NotificationEventType.STORAGE_AUDIT_FAILED,
        VaultAuditRunState.CANCELLED: NotificationEventType.STORAGE_AUDIT_CANCELLED,
    }.get(run.state)
    if event:
        record_event(session, run, event, {}, phase="terminal")
        run.result_recorded = True
        session.add(run)


def record_success(session: Session, run: VaultAuditRun) -> None:
    """Caller commits run completion, baseline and outbox as one transaction."""
    if run.state != VaultAuditRunState.COMPLETED or run.result_recorded:
        return
    assert run.id is not None
    assert run.finished_at is not None
    baseline = session.exec(
        select(VaultAuditRun)
        .where(
            VaultAuditRun.id != run.id,
            VaultAuditRun.mode == run.mode,
            VaultAuditRun.scope == run.scope,
            VaultAuditRun.storage_generation == run.storage_generation,
            VaultAuditRun.state == VaultAuditRunState.COMPLETED,
            col(VaultAuditRun.result_recorded).is_(True),
        )
        .order_by(col(VaultAuditRun.finished_at).desc(), col(VaultAuditRun.id).desc())
    ).first()  # noqa: E712
    run.baseline_run_id = baseline.id if baseline else None
    # Save the immutable observation, so later manual repairs cannot rewrite history.
    previous = (
        json.loads(baseline.regression_json).get("snapshot", {}) if baseline else {}
    )
    snapshot = finding_snapshot(session, run.id)
    summary = compare(previous, snapshot)
    run.regression_json = json.dumps(
        {"snapshot": snapshot, "observed_snapshot": snapshot, "summary": summary},
        sort_keys=True,
    )
    run.result_recorded = True
    if summary["new"] or summary["worsened"]:
        record_event(
            session,
            run,
            NotificationEventType.STORAGE_REGRESSION,
            summary,
            regression_rank=max(
                (
                    value
                    for key, value in snapshot.items()
                    if key not in previous or value > previous[key]
                ),
                default=0,
            ),
        )
    if summary["resolved"] or summary["improved"]:
        record_event(session, run, NotificationEventType.STORAGE_RECOVERY, summary)
    policy = session.get(VaultAuditPolicy, run.mode.value)
    if policy is not None and run.scope == "vault":
        policy.last_success_at = run.finished_at
        if (
            policy.next_due_at is not None
            and run.started_at is not None
            and ensure_utc(policy.next_due_at)
            <= ensure_utc(run.started_at)
            < next_slot(policy, policy.next_due_at)
        ):
            policy.next_due_at = next_slot(policy, ensure_utc(run.finished_at))
        session.add(policy)
    session.add(run)


def _authoritative_hash(file: File, run: VaultAuditRun, session: Session) -> str:
    digest = hashlib.sha256()
    started = time.monotonic()
    consumed = 0
    for chunk in get_backend().stream_chunks(file.path):
        session.refresh(run)
        if run.cancel_requested:
            raise AutoRepairStopped
        consumed += len(chunk)
        run.bytes_read += len(chunk)
        session.add(run)
        session.commit()
        if run.bytes_per_second:
            delay = consumed / run.bytes_per_second - (time.monotonic() - started)
            while delay > 0:
                session.refresh(run)
                if run.cancel_requested:
                    raise AutoRepairStopped
                if run.deadline_at is not None and utcnow() >= ensure_utc(
                    run.deadline_at
                ):
                    raise AutoRepairStopped
                time.sleep(min(delay, 0.2))
                delay = consumed / run.bytes_per_second - (time.monotonic() - started)
        digest.update(chunk)
    return digest.hexdigest()


def repair_safe_findings(session: Session, run: VaultAuditRun) -> None:
    """Only derived outputs with live, verified, managed source identity qualify."""
    from PIL import Image

    from app.db.models import DerivativeKind, DerivativeState
    from app.modules.administration import audit
    from app.modules.derivatives import policy as derivative_policy
    from app.modules.derivatives.kinds import groups_for
    from app.modules.derivatives.repair import now as rederive_now

    assert run.id is not None
    allowed = set(json.loads(run.repair_actions_json)) & SAFE_REPAIR_ACTIONS
    if not allowed:
        return
    before = finding_snapshot(session, run.id)
    for finding in session.exec(
        select(VaultAuditFinding).where(
            VaultAuditFinding.run_id == run.id,
            VaultAuditFinding.state == VaultAuditFindingState.OPEN,
        )
    ).all():
        session.refresh(run)
        if run.cancel_requested:
            break
        if finding.repair_action not in allowed:
            continue
        if run.deadline_at is not None and utcnow() >= ensure_utc(run.deadline_at):
            break
        details = json.loads(finding.details_json)
        file = (
            session.get(File, details.get("file_id"))
            if details.get("file_id")
            else None
        )
        if (
            file is None
            or file.is_external
            or file.deleted_at is not None
            or not file.sha256
            or get_backend().direct_path(file.path) is None
        ):
            continue
        model = session.get(Model, file.model_id)
        if model is None or model.deleted_at is not None:
            continue
        repair_kind = {
            "reparse_metadata": DerivativeKind.METADATA,
            "regenerate_thumbnail": DerivativeKind.THUMBNAIL,
        }.get(finding.repair_action)
        controls = derivative_policy.resolve(session)
        if repair_kind is not None and any(
            repair_kind in group.kinds and not controls[group.definition].enabled
            for group in groups_for(file)
        ):
            continue
        assert file.id is not None
        ok = False
        try:
            if _authoritative_hash(file, run, session) != file.sha256.lower():
                continue
            if (
                finding.repair_action == "reparse_metadata"
                and finding.code == "metadata_missing"
            ):
                present = session.exec(
                    select(Metadata).where(Metadata.file_id == file.id)
                ).first()
                # Verified by the derivation itself: a metadata row alone proves
                # nothing, since the producer is what fills it.
                ok = (
                    present is not None
                    or rederive_now(file.id, [DerivativeKind.METADATA]).get(
                        DerivativeKind.METADATA
                    )
                    == DerivativeState.READY
                )
            elif finding.repair_action == "regenerate_thumbnail" and finding.code in {
                "thumbnail_missing",
                "thumbnail_unreadable",
            }:
                outcome = rederive_now(file.id, [DerivativeKind.THUMBNAIL])
                session.refresh(file)
                if (
                    outcome.get(DerivativeKind.THUMBNAIL) == DerivativeState.READY
                    and file.thumbnail_path
                ):
                    with (
                        get_backend().local_path(file.thumbnail_path) as path,
                        Image.open(path) as image,
                    ):
                        image.verify()
                    ok = True
            ok = ok and _authoritative_hash(file, run, session) == file.sha256.lower()
        except AutoRepairStopped:
            session.rollback()
            break
        except Exception:
            session.rollback()
            ok = False
        audit.record(
            session,
            action="audit.auto_repair",
            resource_type="vault_audit_finding",
            resource_id=finding.id,
            actor_id=None,
            diff={"action": finding.repair_action, "verified": ok, "run_id": run.id},
        )
        if not ok:
            record_event(
                session,
                run,
                NotificationEventType.STORAGE_REPAIR_FAILED,
                {"failed": 1},
                phase=f"repair-{finding.id}",
            )
            session.commit()
        if ok:
            finding.state = VaultAuditFindingState.RESOLVED
            finding.resolved_at = utcnow()
            session.add(finding)
            session.commit()
    after = finding_snapshot(session, run.id)
    summary = compare(before, after)
    if summary["resolved"]:
        record_event(
            session,
            run,
            NotificationEventType.STORAGE_RECOVERY,
            summary,
            phase="repair",
        )
        recorded = json.loads(run.regression_json)
        recorded["snapshot"] = after
        recorded["repair_summary"] = summary
        run.regression_json = json.dumps(recorded, sort_keys=True)
        session.add(run)
        session.commit()
