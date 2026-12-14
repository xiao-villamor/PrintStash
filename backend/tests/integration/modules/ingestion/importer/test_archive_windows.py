"""Archive windows do not expand again until owned staging is released."""

import hashlib
import os
from contextlib import closing
from pathlib import Path
from zipfile import BadZipFile

import pytest

from app.core.cancellation import OperationCancelled
from app.modules.ingestion import importer
from tests.factories.content import gcode, zip_bytes


class _WindowProbe:
    """Delegate real extraction while making one owned output unreleasable."""

    def __init__(self):
        self.extracted = []
        self.blocked: Path | None = None
        self.extract = importer.extract_selected_archive_entries
        self.unlink = Path.unlink
        self.os_unlink = os.unlink

    def extract_entry(self, archive, names, **kwargs):
        self.extracted.append(tuple(names))
        return self.extract(archive, names, **kwargs)

    def remove(self, path, *args, **kwargs):
        if self.blocked is not None and Path(path).name == self.blocked.name:
            raise OSError("owned window cannot be released")
        return self.os_unlink(path, *args, **kwargs)

    def release(self, path, *args, **kwargs):
        if path == self.blocked:
            raise OSError("owned window cannot be released")
        return self.unlink(path, *args, **kwargs)


class TestArchiveReader:
    def test_selection_keeps_the_open_source(self, tmp_path, local_storage):
        source = tmp_path / "source.zip"
        first = gcode(marker="first")
        second = gcode(marker="second")
        source.write_bytes(zip_bytes({"first.gcode": first, "second.gcode": second}))

        with closing(
            importer.iter_archive_entries(source, ["second.gcode", "first.gcode"])
        ) as entries:
            _, first_entry = next(entries)
            first_output = first_entry.path
            assert first_entry.name == "first.gcode"
            assert first_output.read_bytes() == first

            # The next window reads the validated descriptor even if the
            # pathname subsequently refers to a different archive.
            source.rename(tmp_path / "original.zip")
            source.write_bytes(zip_bytes({"second.gcode": b"replacement"}))
            _, second_entry = next(entries)
            second_output = second_entry.path
            assert second_entry.name == "second.gcode"
            assert second_output.read_bytes() == second
            assert not first_output.exists()

        assert not second_output.exists()


class TestArchiveDigest:
    def test_digest_matches_the_materialized_entry(self, tmp_path, local_storage):
        source = tmp_path / "source.zip"
        body = gcode(marker="hashed-during-staging")
        source.write_bytes(zip_bytes({"model.gcode": body}))

        with closing(importer.iter_archive_entries(source, ["model.gcode"])) as entries:
            _, staged = next(entries)
            assert staged.received_sha256() == hashlib.sha256(body).hexdigest()

    def test_refuses_a_digest_after_a_same_length_rewrite(
        self, tmp_path, local_storage
    ):
        source = tmp_path / "source.zip"
        body = gcode(marker="original")
        source.write_bytes(zip_bytes({"model.gcode": body}))

        with closing(importer.iter_archive_entries(source, ["model.gcode"])) as entries:
            _, staged = next(entries)
            original = staged.path.stat()
            staged.path.write_bytes(b"X" * len(body))
            # Make the metadata change deterministic on filesystems where two
            # writes within one clock tick can share timestamps.
            os.utime(
                staged.path,
                ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000),
            )
            with pytest.raises(ValueError, match="batch_snapshot_mismatch"):
                staged.received_sha256()

    def test_refuses_a_digest_after_replacing_the_staged_inode(
        self, tmp_path, local_storage
    ):
        source = tmp_path / "source.zip"
        body = gcode(marker="original")
        source.write_bytes(zip_bytes({"model.gcode": body}))

        with closing(importer.iter_archive_entries(source, ["model.gcode"])) as entries:
            _, staged = next(entries)
            replacement = tmp_path / "replacement.gcode"
            replacement.write_bytes(body)
            replacement.replace(staged.path)
            with pytest.raises(ValueError, match="batch_snapshot_mismatch"):
                staged.received_sha256()
            staged.path.unlink()

    def test_rejects_bad_crc_before_yielding_a_digest(self, tmp_path, local_storage):
        source = tmp_path / "source.zip"
        body = gcode(marker="crc-must-match")
        archive = zip_bytes({"model.gcode": body}, compress=False)
        source.write_bytes(archive.replace(body, b"X" * len(body), 1))

        with (
            closing(importer.iter_archive_entries(source, ["model.gcode"])) as entries,
            pytest.raises(BadZipFile, match="Bad CRC"),
        ):
            next(entries)


class TestWindowRelease:
    def test_stops_before_extracting_when_window_release_fails(
        self, tmp_path, local_storage, monkeypatch
    ):
        source = tmp_path / "durable-source.zip"
        body = zip_bytes(
            {
                "first.gcode": gcode(marker="first-window"),
                "second.gcode": gcode(marker="second-window"),
            }
        )
        source.write_bytes(body)
        probe = _WindowProbe()
        monkeypatch.setattr(
            importer, "extract_selected_archive_entries", probe.extract_entry
        )
        iterator = importer.iter_archive_entries(
            source, ["first.gcode", "second.gcode"]
        )
        entry, staged = next(iterator)
        output = staged.path
        assert entry.name == staged.name == "first.gcode"
        assert output.read_bytes() == gcode(marker="first-window")
        probe.blocked = output
        monkeypatch.setattr(os, "unlink", probe.remove)

        try:
            with pytest.raises(
                importer.ImportError_, match="batch_window_release_failed"
            ):
                next(iterator)
        finally:
            iterator.close()

        assert probe.extracted == [("first.gcode",)]
        assert (
            output.parent.with_name(output.parent.name + ".retired") / output.name
        ).exists()
        assert source.read_bytes() == body

    def test_preserves_cancellation_when_window_release_fails(
        self, tmp_path, local_storage, monkeypatch
    ):
        source = tmp_path / "cancelled-source.zip"
        body = zip_bytes(
            {
                "first.gcode": gcode(marker="cancelled-window"),
                "second.gcode": gcode(marker="never-extracted"),
            }
        )
        source.write_bytes(body)
        probe = _WindowProbe()
        monkeypatch.setattr(
            importer, "extract_selected_archive_entries", probe.extract_entry
        )
        iterator = importer.iter_archive_entries(
            source, ["first.gcode", "second.gcode"]
        )
        _, staged = next(iterator)
        output = staged.path
        probe.blocked = output
        monkeypatch.setattr(os, "unlink", probe.remove)
        cancelled = OperationCancelled("withdrawn while consuming window")

        with pytest.raises(OperationCancelled) as caught:
            iterator.throw(cancelled)

        assert caught.value is cancelled
        assert any(
            "batch_window_release_failed" in note for note in cancelled.__notes__
        )
        assert probe.extracted == [("first.gcode",)]
        assert (
            output.parent.with_name(output.parent.name + ".retired") / output.name
        ).exists()
        assert source.read_bytes() == body

    def test_refuses_to_unlink_a_replaced_window_output(
        self, tmp_path, local_storage, monkeypatch
    ):
        source = tmp_path / "replaced-source.zip"
        body = zip_bytes(
            {
                "first.gcode": gcode(marker="owned-window"),
                "second.gcode": gcode(marker="not-extracted"),
            }
        )
        source.write_bytes(body)
        probe = _WindowProbe()
        monkeypatch.setattr(
            importer, "extract_selected_archive_entries", probe.extract_entry
        )
        iterator = importer.iter_archive_entries(
            source, ["first.gcode", "second.gcode"]
        )
        _, staged = next(iterator)
        output = staged.path
        owned = output.with_suffix(".owned")
        output.rename(owned)
        foreign = b"replacement owned by somebody else"
        output.write_bytes(foreign)

        with pytest.raises(
            importer.WindowReleaseError, match="batch_window_release_failed"
        ):
            next(iterator)

        assert probe.extracted == [("first.gcode",)]
        assert output.read_bytes() == foreign
        assert owned.read_bytes() == gcode(marker="owned-window")
        assert source.read_bytes() == body

    def test_stops_cleanup_when_primary_error_also_prevents_release(
        self, tmp_path, monkeypatch
    ):
        output = tmp_path / "failed-read.gcode"
        body = gcode(marker="failed-read-window")
        output.write_bytes(body)
        probe = _WindowProbe()
        probe.blocked = output
        monkeypatch.setattr(
            Path,
            "unlink",
            lambda path, *args, **kwargs: probe.release(path, *args, **kwargs),
        )
        primary = RuntimeError("source read failed")

        with pytest.raises(RuntimeError, match="source read failed") as caught:
            try:
                raise primary
            finally:
                importer.discard_staged_files((output,), strict=True)

        assert caught.value is primary
        assert any("batch_window_release_failed" in note for note in primary.__notes__)
        assert output.read_bytes() == body


class TestScratchDiscard:
    def test_defers_discard_until_live_window_closes(self, local_storage):
        from app.modules.ingestion import scratch_windows

        with scratch_windows.open_window(
            kind=scratch_windows.WindowKind.DOWNLOAD, max_bytes=16
        ) as window:
            output = window.directory / "result.stl"
            output.write_bytes(b"owned")
            window.seal(output)
            importer.discard_staged_files((output,), strict=True)
            assert output.read_bytes() == b"owned"
        assert not output.exists()


class TestDownloadReplayAdmission:
    @pytest.mark.asyncio
    async def test_blocks_fetch_when_previous_epoch_cannot_release(
        self, local_storage, make_ingest_request, make_user, monkeypatch
    ):
        from app.db.models import IngestRequestKind, JobState
        from app.modules.ingestion import scratch_windows

        request = make_ingest_request(
            make_user(), kind=IngestRequestKind.UPLOAD, state=JobState.FAILED
        )
        old = scratch_windows.create_window(
            kind=scratch_windows.WindowKind.DOWNLOAD,
            max_bytes=16,
            owner=scratch_windows.JobWindowOwner(request.job_id, "old-epoch"),
        )
        output = old.directory / "partial"
        output.write_bytes(b"partial")
        old.seal(output)
        old.detach()
        unlink = os.unlink

        def refuse(path, *args, **kwargs):
            if Path(path).name == "partial":
                raise OSError("controlled unlink refusal")
            return unlink(path, *args, **kwargs)

        def forbidden_resolution(url):
            raise AssertionError("retry fetched before releasing previous bytes")

        monkeypatch.setattr(os, "unlink", refuse)
        monkeypatch.setattr(importer, "_resolve_or_raise", forbidden_resolution)
        with pytest.raises(scratch_windows.WindowCleanupError):
            await importer.download_to_staging(
                "https://example.test/new.stl",
                owner=scratch_windows.JobWindowOwner(request.job_id, "new-epoch"),
            )
        assert (
            old.directory.with_name(old.id + ".retired") / output.name
        ).read_bytes() == b"partial"
        monkeypatch.setattr(os, "unlink", unlink)
        assert scratch_windows.cleanup_window(old.id)


def _claims() -> dict[str, int]:
    import json

    from sqlmodel import select

    from app.db.models import CapacityReservation
    from app.db.session import get_session_factory

    with get_session_factory().scoped_session() as session:
        return {
            row.operation_id: sum(
                item["required_bytes"] for item in json.loads(row.resources_json)
            )
            for row in session.exec(select(CapacityReservation))
            if row.operation_id.startswith("ingestion-scratch:")
        }


def _windows() -> list:
    from sqlmodel import select

    from app.db.models.ingestion_scratch import IngestionScratchWindow
    from app.db.session import get_session_factory

    with get_session_factory().scoped_session() as session:
        return list(session.exec(select(IngestionScratchWindow.id)))


def _sized_members(sizes: dict[str, int]) -> dict[str, bytes]:
    return {
        name: gcode(marker=name) + b";" * (size - len(gcode(marker=name)))
        for name, size in sizes.items()
    }


class TestSelectionWindow:
    def test_one_window_holds_one_member_at_a_time(
        self, tmp_path, local_storage, monkeypatch
    ):
        from app.modules.ingestion import scratch_windows

        members = _sized_members({"a.gcode": 4_000, "b.gcode": 9_000, "c.gcode": 2_000})
        source = tmp_path / "selection.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        created = []
        create = scratch_windows.create_window
        monkeypatch.setattr(
            scratch_windows,
            "create_window",
            lambda **kwargs: created.append(create(**kwargs)) or created[-1],
        )
        extract = importer.extract_selected_archive_entries
        before_extraction = []

        def observed(archive, names, *, staging_dir, **kwargs):
            # The previous member is gone, file and receipt, before the next
            # one is admitted into the same directory.
            before_extraction.append((sorted(os.listdir(staging_dir)), dict(_claims())))
            return extract(archive, names, staging_dir=staging_dir, **kwargs)

        monkeypatch.setattr(importer, "extract_selected_archive_entries", observed)
        seen = []
        with closing(importer.iter_archive_entries(source, list(members))) as entries:
            for entry, staged in entries:
                assert staged.path.read_bytes() == members[entry.name]
                assert (
                    staged.received_sha256()
                    == hashlib.sha256(members[entry.name]).hexdigest()
                )
                seen.append((entry.name, staged.path.parent, _claims()))

        (window,) = created
        assert [name for name, _, _ in seen] == list(members)
        assert {directory for _, directory, _ in seen} == {window.directory}
        assert [claims for _, _, claims in seen] == [
            {window.operation_id: len(members[name])} for name in members
        ]
        assert [listing for listing, _ in before_extraction] == [
            [".ownership.json"]
        ] * 3
        assert not window.directory.exists()
        assert _windows() == [] and _claims() == {}

    def test_skipped_members_open_no_window(self, tmp_path, local_storage):
        source = tmp_path / "skipped.zip"
        source.write_bytes(zip_bytes({"a.gcode": gcode(marker="a")}))

        with closing(
            importer.iter_archive_entries(
                source, ["a.gcode"], skip_entry=lambda entry: True
            )
        ) as entries:
            assert list(entries) == []

        assert _windows() == [] and _claims() == {}

    def test_concurrent_selections_charge_each_current_member_once(
        self, tmp_path, local_storage
    ):
        left = _sized_members({"l1.gcode": 3_000, "l2.gcode": 12_000})
        right = _sized_members({"r1.gcode": 20_000, "r2.gcode": 1_000})
        (tmp_path / "left.zip").write_bytes(zip_bytes(left, compress=False))
        (tmp_path / "right.zip").write_bytes(zip_bytes(right, compress=False))
        first = importer.iter_archive_entries(tmp_path / "left.zip", list(left))
        second = importer.iter_archive_entries(tmp_path / "right.zip", list(right))
        observed = []
        with closing(first), closing(second):
            for entries in (first, second, first, second):
                next(entries)
                observed.append(sorted(_claims().values()))

        assert observed == [
            [3_000],
            [3_000, 20_000],
            [12_000, 20_000],
            [1_000, 12_000],
        ]
        assert _windows() == [] and _claims() == {}

    def test_a_refused_larger_member_releases_the_window(
        self, tmp_path, local_storage, monkeypatch
    ):
        from app.core.config import _overlay
        from app.core.errors import OperationError

        members = _sized_members({"small.gcode": 2_000, "large.gcode": 50_000})
        source = tmp_path / "refused.zip"
        # Kept, not rebuilt: a ZIP stamps each entry with the current time.
        original = zip_bytes(members, compress=False)
        source.write_bytes(original)
        entries = importer.iter_archive_entries(source, list(members))
        _, staged = next(entries)
        monkeypatch.setitem(_overlay, "storage_min_free_bytes", 10**18)

        with pytest.raises(OperationError, match="storage_capacity_exceeded"):
            next(entries)

        assert not staged.path.exists()
        assert not staged.path.parent.exists()
        assert _windows() == [] and _claims() == {}
        assert source.read_bytes() == original

    def test_cancellation_retires_the_selection_window(self, tmp_path, local_storage):
        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000, "c.gcode": 1_000})
        source = tmp_path / "cancelled.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        entries = importer.iter_archive_entries(source, list(members))
        next(entries)
        _, staged = next(entries)
        cancelled = OperationCancelled("withdrawn during the second member")

        with pytest.raises(OperationCancelled) as caught:
            entries.throw(cancelled)

        assert caught.value is cancelled
        assert not getattr(cancelled, "__notes__", None)
        assert not staged.path.parent.exists()
        assert _windows() == [] and _claims() == {}


class TestReadAhead:
    def test_a_replay_never_expands_a_skipped_member(
        self, tmp_path, local_storage, monkeypatch
    ):
        members = _sized_members({"new.gcode": 2_000, "committed.gcode": 3_000})
        source = tmp_path / "replay.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        read = []
        extract = importer.extract_selected_archive_entries

        def observe(archive, names, **kwargs):
            read.extend(names)
            return extract(archive, names, **kwargs)

        monkeypatch.setattr(importer, "extract_selected_archive_entries", observe)
        with closing(
            importer.iter_archive_entries(
                source,
                list(members),
                prepare_next=True,
                skip_entry=lambda entry: entry.name == "committed.gcode",
            )
        ) as entries:
            _, first = next(entries)
            if first.on_reserved is not None:
                first.on_reserved()
            assert list(entries) == []

        assert read == ["new.gcode"]
        assert _windows() == [] and _claims() == {}

    @pytest.mark.parametrize(
        ("first_size", "second_size"),
        [(600_000, 600_000), (1024**2, 0), (0, 1024**2)],
        ids=["both-large", "empty-next", "empty-first"],
    )
    def test_combined_budget_keeps_large_neighbours_serial(
        self, tmp_path, local_storage, monkeypatch, first_size, second_size
    ):
        from app.core.config import _overlay

        monkeypatch.setitem(_overlay, "ingestion_batch_max_files", 2)
        monkeypatch.setitem(_overlay, "ingestion_batch_max_mb", 1)
        members = {"a.gcode": b";" * first_size, "b.gcode": b";" * second_size}
        source = tmp_path / "large.zip"
        source.write_bytes(zip_bytes(members, compress=False))

        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is None
            assert list(_claims().values()) == [max(1, first_size)]
            _, second = next(entries)
            assert second.path.parent == first.path.parent
            assert not first.path.exists()
            assert second.path.read_bytes() == members[second.name]

        assert _windows() == [] and _claims() == {}

    def test_a_stale_reservation_cannot_supply_another_member(
        self, tmp_path, local_storage
    ):
        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000, "c.gcode": 4_000})
        source = tmp_path / "order.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is not None
            # The first member was consumed without publishing. Its stale
            # callback must never fill the third slot with a second copy of b.
            _, second = next(entries)
            with pytest.raises(RuntimeError, match="archive_entry_expired"):
                first.on_reserved()
            assert list(_claims().values()) == [3_000]
            assert second.on_reserved is not None
            second.on_reserved()
            entry, third = next(entries)
            assert entry.name == third.name == "c.gcode"
            assert third.path.read_bytes() == members[entry.name]

        with pytest.raises(RuntimeError, match="archive_entry_expired"):
            second.on_reserved()
        assert _windows() == [] and _claims() == {}

    def test_refused_lookahead_reuses_the_current_window(
        self, tmp_path, local_storage, monkeypatch
    ):
        from app.core.config import _overlay

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000})
        source = tmp_path / "tight.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            with monkeypatch.context() as reservation:
                reservation.setitem(_overlay, "storage_min_free_bytes", 10**18)
                assert first.on_reserved is not None
                first.on_reserved()
            assert first.path.read_bytes() == members[first.name]
            assert list(_claims().values()) == [2_000]
            _, second = next(entries)
            assert second.path.parent == first.path.parent
            assert second.path.read_bytes() == members[second.name]
            assert list(_claims().values()) == [3_000]

        assert _windows() == [] and _claims() == {}

    def test_an_empty_spare_needs_fresh_admission_before_reuse(
        self, tmp_path, local_storage, monkeypatch
    ):
        from app.core.config import _overlay

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000, "c.gcode": 2_000})
        source = tmp_path / "credit.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is not None
            first.on_reserved()
            assert sorted(_claims().values()) == [2_000, 3_000]
            _, second = next(entries)
            assert not first.path.exists()
            assert sorted(_claims().values()) == [0, 3_000]

            # Same size as the first entry. The old admission cannot cover
            # this new allocation once the first output has been released.
            with monkeypatch.context() as reservation:
                reservation.setitem(_overlay, "storage_min_free_bytes", 10**18)
                assert second.on_reserved is not None
                second.on_reserved()
                assert sorted(_claims().values()) == [0, 3_000]
            _, third = next(entries)
            assert third.path.parent == second.path.parent
            assert third.path.read_bytes() == members[third.name]
            assert sorted(_claims().values()) == [0, 2_000]
        assert _windows() == [] and _claims() == {}

    def test_partial_write_is_never_delivered_or_reused(
        self, tmp_path, local_storage, monkeypatch
    ):
        import errno
        from contextlib import contextmanager

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000})
        source = tmp_path / "short.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        fdopen = os.fdopen
        partial = []

        @contextmanager
        def fail_write(fd, mode, *args, **kwargs):
            with fdopen(fd, mode, *args, **kwargs) as stream:
                if mode == "wb":

                    def write(chunk):
                        assert chunk == members["b.gcode"]
                        partial.append(os.write(stream.fileno(), chunk[:8]))
                        raise OSError(errno.EIO, "failed after partial write")

                    stream.write = write
                yield stream

        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is not None
            with monkeypatch.context() as fault:
                fault.setattr(os, "fdopen", fail_write)
                first.on_reserved()
                assert first.path.read_bytes() == members[first.name]
                with pytest.raises(OSError) as exc:
                    next(entries)
            assert exc.value.errno == errno.EIO
        assert partial == [8]
        assert _windows() == [] and _claims() == {}
        with closing(importer.iter_archive_entries(source, ["b.gcode"])) as retry:
            _, output = next(retry)
            assert output.path.read_bytes() == members[output.name]
        assert _windows() == [] and _claims() == {}

    @pytest.mark.parametrize("cut", ["recovered", "cleanup-fails"])
    def test_retries_overlapping_enospc_in_series(
        self, tmp_path, local_storage, monkeypatch, cut
    ):
        import errno
        import stat
        import threading

        from app.modules.ingestion import scratch_windows

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000, "c.gcode": 4_000})
        source = tmp_path / "overlap.zip"
        original = zip_bytes(members, compress=False)
        source.write_bytes(original)
        attempts = []
        partials = []
        failed = threading.Event()
        expand = importer.extract_selected_archive_entries
        sync, unlink = os.fsync, Path.unlink

        def expand_with_probe(archive, names, *, staging_dir, **kwargs):
            (name,) = names
            attempts.append(name)
            if name == "b.gcode" and failed.is_set():
                assert not first.path.exists()
                assert all(not path.parent.exists() for path in partials)
            try:
                return expand(archive, names, staging_dir=staging_dir, **kwargs)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    partials.extend(staging_dir.glob(".printstash-stage-*"))
                    failed.set()
                raise

        def sync_with_pressure(fd):
            info = os.fstat(fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_size == len(members["b.gcode"])
                and first.path.exists()
            ):
                raise OSError(errno.ENOSPC, "coexisting windows filled the disk")
            if (
                cut == "cleanup-fails"
                and partials
                and stat.S_ISDIR(info.st_mode)
                and (retired := partials[0].parent.with_suffix(".retired")).exists()
                and os.path.samestat(info, retired.stat())
            ):
                raise OSError(errno.EIO, "cannot sync retirement")
            sync(fd)

        def refuse_best_effort_unlink(path, *args, **kwargs):
            if path.name.startswith(".printstash-stage-") and first.path.exists():
                raise OSError(errno.EIO, "controlled temp unlink refusal")
            return unlink(path, *args, **kwargs)

        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            entry, first = next(entries)
            assert first.on_reserved is not None
            assert first.path.read_bytes() == members[entry.name]
            with monkeypatch.context() as fault:
                fault.setattr(
                    importer, "extract_selected_archive_entries", expand_with_probe
                )
                fault.setattr(os, "fsync", sync_with_pressure)
                fault.setattr(Path, "unlink", refuse_best_effort_unlink)
                first.on_reserved()
                assert failed.wait(timeout=3)
                assert len(partials) == 1
                assert partials[0].read_bytes() == members["b.gcode"]

                if cut == "cleanup-fails":
                    with pytest.raises(importer.WindowReleaseError) as caught:
                        next(entries)
                    assert isinstance(
                        caught.value.__cause__, scratch_windows.WindowCleanupError
                    )
                    assert attempts == ["b.gcode"]
                    assert len(_windows()) == 1
                    assert list(_claims().values()) == [3_000]
                else:
                    for name in ("b.gcode", "c.gcode"):
                        entry, output = next(entries)
                        assert entry.name == name
                        assert output.path.read_bytes() == members[name]
                        digest = hashlib.sha256(members[name]).hexdigest()
                        assert output.received_sha256() == digest
                        assert list(_claims().values()) == [len(members[name])]
                        assert output.on_reserved is None
                    assert attempts == ["b.gcode", "b.gcode", "c.gcode"]

        for identifier in _windows():
            assert scratch_windows.cleanup_window(identifier)
        assert source.read_bytes() == original
        assert _windows() == [] and _claims() == {}

    @pytest.mark.parametrize("cut", ["sync", "no_space", "crc"])
    def test_a_failed_preparation_cannot_yield_an_entry(
        self, tmp_path, local_storage, monkeypatch, cut
    ):
        import errno
        import stat

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000})
        source = tmp_path / "interrupted.zip"
        contents = zip_bytes(members, compress=False)
        if cut == "crc":
            contents = contents.replace(members["b.gcode"], b"!" * 3_000)
        source.write_bytes(contents)
        sync = os.fsync
        failed_syncs = []

        def fail_second_sync(fd):
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_size == 3_000:
                failed_syncs.append(info.st_size)
                raise OSError(errno.ENOSPC if cut == "no_space" else errno.EIO, cut)
            return sync(fd)

        if cut != "crc":
            monkeypatch.setattr(os, "fsync", fail_second_sync)
        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is not None
            first.on_reserved()
            assert first.path.read_bytes() == members[first.name]
            with pytest.raises(BadZipFile if cut == "crc" else OSError) as exc:
                next(entries)
            if isinstance(exc.value, OSError):
                assert exc.value.errno == (
                    errno.ENOSPC if cut == "no_space" else errno.EIO
                )

        assert len(failed_syncs) == {"no_space": 2, "sync": 1, "crc": 0}[cut]
        assert source.read_bytes() == contents
        assert _windows() == [] and _claims() == {}

    @pytest.mark.parametrize("withdraw", [False, True])
    def test_a_lost_scratch_claim_never_masks_withdrawal(
        self, tmp_path, local_storage, withdraw
    ):
        from app.db.session import get_session_factory
        from app.modules.storage.capacity import CapacityManager

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000})
        source = tmp_path / "lost.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        with pytest.raises(
            OperationCancelled if withdraw else importer.WindowReleaseError
        ):
            with closing(
                importer.iter_archive_entries(source, list(members), prepare_next=True)
            ) as entries:
                _, first = next(entries)
                [operation] = _claims()
                assert first.on_reserved is not None
                first.on_reserved()
                assert len(_claims()) == 2
                CapacityManager(get_session_factory()).release(operation)
                if withdraw:
                    raise OperationCancelled()
                next(entries)
        assert _windows() == [] and _claims() == {}

    def test_early_close_joins_the_reader_before_retiring_its_space(
        self, tmp_path, local_storage, monkeypatch
    ):
        import threading
        import time

        from app.core.cancellation import checkpoint

        members = _sized_members({"a.gcode": 2_000, "b.gcode": 3_000})
        source = tmp_path / "cancel.zip"
        source.write_bytes(zip_bytes(members, compress=False))
        entered = threading.Event()
        stopped = threading.Event()
        expand = importer.extract_selected_archive_entries

        def wait_for_cancellation(archive, names, **kwargs):
            if names == ["b.gcode"]:
                entered.set()
                deadline = time.monotonic() + 5
                try:
                    while time.monotonic() < deadline:
                        checkpoint(force=True)
                        stopped.wait(timeout=0.01)
                except OperationCancelled:
                    if kwargs["staging_dir"].is_dir():
                        stopped.set()
                    raise
            return expand(archive, names, **kwargs)

        monkeypatch.setattr(
            importer, "extract_selected_archive_entries", wait_for_cancellation
        )
        with closing(
            importer.iter_archive_entries(source, list(members), prepare_next=True)
        ) as entries:
            _, first = next(entries)
            assert first.on_reserved is not None
            first.on_reserved()
            assert entered.wait(timeout=3)
            assert sorted(_claims().values()) == [2_000, 3_000]

        assert stopped.is_set()
        assert _windows() == [] and _claims() == {}
