"""A remote epoch counts each key once and resumes where it was cut."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlmodel import Session, col, func, select

from app.db.models import (
    ExternalLibrary,
    ExternalLibraryCheckpoint,
    ExternalLibraryObservation,
    File,
    LibrarySourceKind,
)
from app.db.scopes import live
from app.modules.sources import external_library
from app.modules.sources.external_library import remote_scan
from app.modules.sources.library_source import SourceContent, SourceEntry, SourcePage
from tests.factories import build_file, build_model
from tests.integration.modules.sources.external_library._helpers import (
    drop_gcode,
    gcode_bytes,
)


class PagedSource:
    """Serves the given keys in the given pages; ``None`` starts a listing.

    Each page's cursors name the page and position to resume from, so a slice
    cut after an object asks only for what follows it.
    """

    def __init__(self, folder: Path, pages: Sequence[Sequence[str]]) -> None:
        self.folder = folder
        self.pages = pages
        self.reads: list[str] = []
        self.unreadable: str | None = None

    def _entry(self, key: str) -> SourceEntry:
        return SourceEntry(key, len(gcode_bytes(key)), etag=f"etag-{key}")

    def list_page(self, _prefix: str, *, cursor: str | None, limit: int) -> SourcePage:
        page, start = (int(part) for part in (cursor or "0:0").split(":"))
        keys = self.pages[page]
        last = page + 1 == len(self.pages)
        return SourcePage(
            tuple(self._entry(key) for key in keys[start:]),
            None if last else f"{page + 1}:0",
            last,
            1,
            entry_cursors=tuple(
                f"{page}:{index + 1}" for index in range(start, len(keys))
            ),
        )

    @contextmanager
    def materialize(self, key: str, *, expected=None):
        if key == self.unreadable:
            raise RuntimeError("connection reset")
        self.reads.append(key)
        path = drop_gcode(self.folder, Path(key).name, marker=key)
        yield SourceContent(path, self._entry(key))


@pytest.fixture
def library(make_external_library) -> ExternalLibrary:
    return make_external_library(
        "", source_kind=LibrarySourceKind.S3, source_prefix="models"
    )


@pytest.fixture
def serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def install(*pages: Sequence[str]) -> PagedSource:
        source = PagedSource(tmp_path / "downloads", pages)
        monkeypatch.setattr(remote_scan, "source_for_library", lambda _lib: source)
        return source

    return install


def _indexed(session: Session, library: ExternalLibrary, key: str) -> File:
    return build_file(
        session,
        build_model(session, name=f"model-{key}"),
        filename=Path(key).name,
        external=True,
        external_library_id=library.id,
        source_key=key,
        path=f"source://1/{key}",
    )


def _live_keys(session: Session, library: ExternalLibrary) -> list[str | None]:
    session.expire_all()
    return list(
        session.exec(
            select(File.source_key)
            .where(File.external_library_id == library.id, live(File))
            .order_by(col(File.source_key))
        ).all()
    )


def _checkpoint(session: Session, library: ExternalLibrary):
    session.expire_all()
    return session.exec(
        select(ExternalLibraryCheckpoint).where(
            ExternalLibraryCheckpoint.library_id == library.id
        )
    ).one()


class TestRemoteEpoch:
    def test_a_key_repeated_on_a_later_page_is_counted_once(
        self, db_session: Session, library: ExternalLibrary, serve
    ) -> None:
        source = serve(
            ["models/a.gcode", "models/b.gcode"], ["models/b.gcode", "models/c.gcode"]
        )

        first = external_library.scan_remote_library(library.id)
        second = external_library.scan_remote_library(library.id)

        assert (first["added"], first["complete"]) == (2, False)
        assert (second["added"], second["skipped"], second["removed"]) == (1, 1, 0)
        assert second["complete"] is True
        assert source.reads == ["models/a.gcode", "models/b.gcode", "models/c.gcode"]
        assert _live_keys(db_session, library) == [
            "models/a.gcode",
            "models/b.gcode",
            "models/c.gcode",
        ]
        observed = db_session.exec(
            select(func.count()).select_from(ExternalLibraryObservation)
        ).one()
        assert observed == 3

    def test_a_scan_cut_between_objects_resumes_after_the_last_one(
        self, db_session: Session, library: ExternalLibrary, serve
    ) -> None:
        for key in ("models/gone.gcode", "models/a.gcode"):
            _indexed(db_session, library, key)
        source = serve(["models/a.gcode", "models/b.gcode"])
        source.unreadable = "models/b.gcode"

        cut = external_library.scan_remote_library(library.id)

        assert (cut["error"], cut["aborted"]) == ("connection reset", True)
        assert _live_keys(db_session, library) == [
            "models/a.gcode",
            "models/gone.gcode",
        ]
        checkpoint = _checkpoint(db_session, library)
        epoch = checkpoint.epoch
        assert (checkpoint.cursor, checkpoint.complete) == ("0:1", False)

        source.unreadable = None
        checkpoint.backoff_until = None
        db_session.add(checkpoint)
        db_session.commit()
        resumed = external_library.scan_remote_library(library.id)

        assert resumed["epoch"] == epoch
        assert source.reads == ["models/a.gcode", "models/b.gcode"]
        assert (resumed["added"], resumed["removed"]) == (1, 1)
        assert _live_keys(db_session, library) == ["models/a.gcode", "models/b.gcode"]

    def test_a_blocked_epoch_counts_every_absence_beside_its_sample(
        self, db_session: Session, library: ExternalLibrary, serve
    ) -> None:
        keys = [f"models/part-{index:02}.gcode" for index in range(22)]
        for key in reversed(keys):
            _indexed(db_session, library, key)
        serve(["models/readme.txt"])

        result = external_library.scan_remote_library(library.id)

        db_session.refresh(library)
        assert result["error"] == "mass_removal_blocked"
        assert result["pending_removals"] == library.pending_removal_count == 22
        assert result["missing_sample"] == keys[:20]
        assert _live_keys(db_session, library) == keys
