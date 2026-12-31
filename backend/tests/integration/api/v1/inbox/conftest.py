"""Shared setup for the `/inbox` endpoint groups.

Capture-upload slots carry storage receipts and staging leases that outlive the row wipe
between tests, so the autouse fixture here clears them; without it a reused inbox id
inherits a previous test's lease and the failure lands somewhere unrelated.

`no_egress` is the one stand-in every capture test needs: `create` validates the source
URL by resolving it, which is a real network call. Patching that single boundary is what
keeps these integration tests — everything else, including the background resolve
scheduling, stays real.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Iterable
from functools import wraps
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.db.models import (
    CaptureUploadSlot,
    InboxItem,
    InboxItemState,
    Job,
    JobKind,
    JobState,
    StagingLease,
    StorageDeleteIntent,
    User,
)
from app.db.session import SessionFactory, get_session_factory
from app.modules.ingestion import importer, scratch_windows
from app.modules.ingestion.inbox import resolution, stored_data
from app.schemas.inbox import CaptureUploadSlotsCreate

CANONICAL_URL = "https://makerworld.com/en/models/1234-widget"
PHOTO = "a" * 64


@pytest.fixture(autouse=True)
def _isolate_capture_slot_lifecycle_rows(db_session: Session) -> None:
    """The shared SQLite reset predates capture slots; avoid reused inbox ids."""
    db_session.exec(delete(StorageDeleteIntent))
    db_session.exec(delete(StagingLease))
    db_session.exec(delete(CaptureUploadSlot))
    db_session.commit()


@pytest.fixture
def no_egress(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stop the source URL being resolved, and record what resolve ran for.

    Resolving is the ``ingestion.inbox_resolve`` Job's step, so the list fills when a test
    drains the engine. The stand-in moves the item on to review exactly as a
    real resolve does, or the resolve source would keep reporting it.
    """
    monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)
    resolved: list[int] = []

    async def fake_resolve(
        item_id: int,
        *,
        owner: scratch_windows.JobWindowOwner,
        session_factory: SessionFactory,
    ) -> None:
        assert session_factory is get_session_factory()
        with session_factory.scoped_session() as session:
            job = session.get(Job, owner.job_id)
            assert job is not None
            assert job.subject_key == f"inbox_item/{item_id}"
            assert job.execution_epoch == owner.execution_epoch
            assert job.state == JobState.RUNNING
            resolved.append(item_id)
            row = session.get(InboxItem, item_id)
            if row is not None and row.state == InboxItemState.CAPTURED:
                row.state = InboxItemState.REVIEW
                session.add(row)
                session.commit()

    monkeypatch.setattr(resolution, "resolve", fake_resolve)
    return resolved


@pytest.fixture
def queued_imports() -> Callable[[], list[tuple[int, list[str]]]]:
    """What the router queued: each queued import Job's item and its selection.

    Nothing drains the engine here, so an accepted import stays queued and the
    selection it will run is the one recorded on the item.
    """

    def read() -> list[tuple[int, list[str]]]:
        with get_session_factory().scoped_session() as session:
            rows = session.exec(
                select(InboxItem)
                .join(Job, col(Job.id) == col(InboxItem.job_id))
                .where(
                    col(Job.kind) == JobKind.INGESTION_INBOX_IMPORT,
                    col(Job.state) == JobState.QUEUED,
                )
                .order_by(col(InboxItem.id))
            ).all()
            return [
                (row.id, stored_data.selected_ids(row.manifest_json))
                for row in rows
                if row.id is not None
            ]

    return read


def capture_source(
    *, provider: str = "makerworld", canonical_url: str = CANONICAL_URL
) -> dict[str, Any]:
    """A well-formed browser-extension provenance block."""
    return {
        "provider": provider,
        "canonical_url": canonical_url,
        "source_item_id": "1234",
        "source_revision": None,
        "adapter_version": "extension-v1",
        "fields": {"title": {"value": "Widget", "origin": "confirmed"}},
        "tags": [],
    }


def slot_payload(data: bytes = b"slot-owned") -> CaptureUploadSlotsCreate:
    """A one-file capture whose slot expects exactly `data`."""
    return CaptureUploadSlotsCreate.model_validate(
        {
            "source_url": CANONICAL_URL,
            "capture_source": capture_source(),
            "files": [
                {
                    "id": "widget.3mf",
                    "filename": "widget.3mf",
                    "media_type": "application/octet-stream",
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            ],
        }
    )


@pytest.fixture
def make_item(db_session: Session):
    """A pending-import row in whatever state the test needs."""

    def build(owner: User, **overrides: Any) -> InboxItem:
        row = InboxItem(
            **{
                "owner_user_id": owner.id,
                "source_url": "https://example.com/model",
                "source_hostname": "example.com",
                "state": InboxItemState.CAPTURED,
                **overrides,
            }
        )
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        return row

    return build


@pytest.fixture
def unsigned_filesystem_identities(
    local_storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report every device and inode number with the unsigned high bit set.

    Some volumes (FUSE, NFS and union filesystems among them) hand out 64-bit
    identities for files, directories and lock files alike. Flipping the bit
    on every stat result keeps comparisons consistent while making any
    identity column that cannot hold an unsigned value overflow.
    """

    def with_unsigned_identity(read_stat):
        @wraps(read_stat)
        def read(*args, **kwargs):
            info = read_stat(*args, **kwargs)
            fields = list(info)
            fields[stat.ST_DEV] = info.st_dev | (1 << 63)
            fields[stat.ST_INO] = info.st_ino | (1 << 63)
            return os.stat_result(
                fields,
                {
                    "st_atime_ns": info.st_atime_ns,
                    "st_mtime_ns": info.st_mtime_ns,
                    "st_ctime_ns": info.st_ctime_ns,
                },
            )

        return read

    monkeypatch.setattr(os, "lstat", with_unsigned_identity(os.lstat))
    monkeypatch.setattr(os, "stat", with_unsigned_identity(os.stat))
    monkeypatch.setattr(os, "fstat", with_unsigned_identity(os.fstat))


class Library:
    """One account's captures, driven through the routes the extension calls."""

    def __init__(self, client: TestClient, headers: dict[str, str], drain) -> None:
        self.client, self.headers, self.drain = client, headers, drain

    def start(self, files: Iterable[str], **payload: Any) -> dict[str, Any]:
        response = self.client.post(
            "/api/v1/inbox/capture-sessions",
            headers=self.headers,
            json={
                "request_key": "first",
                "source_url": CANONICAL_URL,
                "capture_source": capture_source(),
                "title": "Hinged Box",
                "files": [
                    {"id": name, "name": name, "file_type": name.rsplit(".")[-1]}
                    for name in files
                ],
                **payload,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["item"]

    def _send(self, path: str, name: str, media_type: str, body: bytes) -> None:
        declared = self.client.post(
            path,
            headers=self.headers,
            json={
                "id": PHOTO if media_type == "image/png" else name,
                "filename": name,
                "media_type": media_type,
                "size_bytes": len(body),
                "sha256": hashlib.sha256(body).hexdigest(),
            },
        )
        assert declared.status_code == 201, declared.text
        sent = self.client.put(
            f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
            headers={**self.headers, "Content-Type": media_type},
            content=body,
        )
        assert sent.status_code == 200, sent.text

    def upload(
        self, item_id: int, files: dict[str, bytes], *, photo: bytes | None = None
    ) -> None:
        for name, body in files.items():
            self._send(
                f"/api/v1/inbox/{item_id}/capture-files",
                name,
                "application/octet-stream",
                body,
            )
        if photo is not None:
            self._send(
                f"/api/v1/inbox/{item_id}/capture-images/0",
                "photo.png",
                "image/png",
                photo,
            )
        done = self.client.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize", headers=self.headers
        )
        assert done.status_code == 200, done.text

    def accept(self, item_id: int, selected: list[str] | None = None) -> dict[str, Any]:
        accepted = self.client.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=self.headers,
            json={"selected_ids": selected or []},
        )
        assert accepted.status_code == 200, accepted.text
        self.drain()
        return self.item(item_id)

    def capture(
        self,
        files: dict[str, bytes],
        *,
        photo: bytes | None = None,
        **payload: Any,
    ) -> dict[str, Any]:
        if photo is not None:
            payload["gallery"] = [{"id": PHOTO, "name": "photo.png"}]
        item_id = self.start(files, **payload)["id"]
        self.upload(item_id, files, photo=photo)
        return self.accept(item_id)

    def item(self, item_id: int) -> dict[str, Any]:
        response = self.client.get(f"/api/v1/inbox/{item_id}", headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()

    def group(self, multipart_id: int) -> dict[str, Any]:
        response = self.client.get(
            f"/api/v1/multipart-models/{multipart_id}", headers=self.headers
        )
        assert response.status_code == 200, response.text
        return response.json()

    def composition(self, multipart_id: int) -> dict[str, list[int]]:
        return {
            part["name"]: [model["id"] for model in part["models"]]
            for part in self.group(multipart_id)["parts"]
        }


@pytest.fixture
def library(client: TestClient, user_headers, work_engine, no_egress) -> Library:
    return Library(
        client, user_headers("grouping", is_superuser=True), work_engine.drain
    )
