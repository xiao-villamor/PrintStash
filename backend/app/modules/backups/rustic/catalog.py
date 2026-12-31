"""Rebuildable recovery points. Only an exact publication can establish ownership."""

import re
from collections.abc import Sequence

from sqlmodel import Session, select

from app.db.models.rustic import RusticSnapshot

from .cli import RusticError, Snapshot


def tags(run_id: str, digest: str, *, scheduled: bool) -> tuple[str, ...]:
    return (
        "printstash-v1",
        "ps-backup-" + run_id,
        "ps-sha256-" + digest,
        "scheduled" if scheduled else "manual",
    )


def _value(snapshot: Snapshot, prefix: str, length: int) -> str | None:
    matches = [
        tag.removeprefix(prefix) for tag in snapshot.tags if tag.startswith(prefix)
    ]
    if len(matches) == 1 and re.fullmatch(r"[a-f0-9]{%d}" % length, matches[0]):
        return matches[0]
    return None


def inventory(key: str, snapshots: Sequence[Snapshot]) -> list[RusticSnapshot]:
    entries = []
    seen = set()
    for item in snapshots:
        if item.id in seen:
            raise RusticError("rustic_ambiguous_snapshot")
        seen.add(item.id)
        if item.error_count or "printstash-v1" not in item.tags:
            continue
        run_id = _value(item, "ps-backup-", 32)
        digest = _value(item, "ps-sha256-", 64)
        if run_id and digest:
            entries.append(
                RusticSnapshot(
                    repository_id=key,
                    snapshot_id=item.id,
                    backup_id=run_id,
                    manifest_sha256=digest,
                    created_at=item.time,
                    original=None if item.original == item.id else item.original,
                    size_bytes=item.size_bytes,
                    added_bytes=item.added_bytes,
                    scheduled="scheduled" in item.tags and "manual" not in item.tags,
                )
            )
    return entries


def replace(session: Session, key: str, entries: list[RusticSnapshot]) -> None:
    old = {
        e.snapshot_id: e
        for e in session.exec(
            select(RusticSnapshot).where(RusticSnapshot.repository_id == key)
        )
    }
    for entry in entries:
        previous = old.pop(entry.snapshot_id, None)
        if previous is None:
            session.add(entry)
        elif (
            previous.manifest_sha256 != entry.manifest_sha256
            or previous.backup_id != entry.backup_id
        ):
            raise RusticError("rustic_catalog_conflict")
    for missing in old.values():
        session.delete(missing)


def unique(
    entries: list[RusticSnapshot],
    *,
    digest: str | None,
    snapshot_id: str | None = None,
    run_id: str | None = None,
    original: str | None = None,
) -> RusticSnapshot:
    matches = [
        item
        for item in entries
        if item.manifest_sha256 == digest
        and (snapshot_id is None or item.snapshot_id == snapshot_id)
        and (run_id is None or item.backup_id == run_id)
        and (original is None or item.original == original)
    ]
    if not matches:
        raise RusticError("rustic_snapshot_missing")
    if len(matches) != 1:
        raise RusticError("rustic_ambiguous_snapshot")
    return matches[0]
