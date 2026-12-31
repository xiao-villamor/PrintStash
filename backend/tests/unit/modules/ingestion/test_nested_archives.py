"""Archives inside an uploaded archive open as folders of one reviewable ZIP.

The uploaded archive is layer 1. Each inner archive either opens, adding its
files under a folder named after it, or is skipped with one reason while its
siblings still open. The limits bound each archive and every opened layer
together, and the view must be the same bytes every time it is built.
"""

from __future__ import annotations

import hashlib
import os
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from printstash_core.files.archives import ArchiveLimits, ArchivePolicyError

from app.modules.ingestion import archive_formats
from app.modules.ingestion.archive_formats import ArchiveFormat
from app.modules.ingestion.nested_archives import (
    ArchiveSkipReason,
    ArchiveView,
    ExpandedArchive,
    NestedLimits,
    SkippedArchive,
    nested_view,
    skip_reason,
)
from tests.factories.content import (
    encrypted_zip_bytes,
    rar_bytes,
    seven_zip_bytes,
    tar_bytes,
    zip_bytes,
)

ARCHIVE = ArchiveLimits(
    max_entries=50,
    max_entry_bytes=8 << 20,
    max_total_bytes=16 << 20,
    max_central_directory_bytes=1 << 20,
    max_path_bytes=200,
    max_depth=8,
)


def _limits(
    *, layers: int = 3, ratio: int = 200, archive: ArchiveLimits = ARCHIVE
) -> NestedLimits:
    return NestedLimits(archive=archive, layers=layers, compression_ratio=ratio)


class _Workspaces:
    """Directories handed to the view, recording every one still open."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._count = 0
        self.open: set[Path] = set()
        self.requested: list[int] = []

    @contextmanager
    def __call__(self, max_bytes: int) -> Iterator[Path]:
        self._count += 1
        self.requested.append(max_bytes)
        directory = self._root / f"workspace-{self._count}"
        directory.mkdir()
        self.open.add(directory)
        try:
            yield directory
        finally:
            for child in directory.iterdir():
                child.unlink()
            directory.rmdir()
            self.open.discard(directory)


@pytest.fixture
def workspaces(tmp_path: Path) -> _Workspaces:
    root = tmp_path / "workspaces"
    root.mkdir()
    return _Workspaces(root)


@contextmanager
def _view(
    tmp_path: Path,
    workspaces: _Workspaces,
    entries: dict[str, bytes],
    limits: NestedLimits | None = None,
) -> Iterator[ArchiveView]:
    outer = tmp_path / "bundle.zip"
    outer.write_bytes(zip_bytes(entries))
    with nested_view(
        outer,
        limits=limits or _limits(),
        workspace=workspaces,
        on_chunk=lambda: None,
    ) as view:
        yield view


def _members(view: ArchiveView) -> dict[str, bytes]:
    with zipfile.ZipFile(view.path) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def _skipped(view: ArchiveView) -> dict[str, ArchiveSkipReason]:
    return {archive.path: archive.reason for archive in view.skipped}


INNER_FORMATS: list[tuple[str, Callable[[dict[str, bytes]], bytes]]] = [
    ("arm.zip", zip_bytes),
    ("arm.tar.gz", tar_bytes),
    ("arm.tgz", tar_bytes),
    ("arm.tar.bz2", lambda entries: tar_bytes(entries, compression="bz2")),
    ("arm.tar.xz", lambda entries: tar_bytes(entries, compression="xz")),
    ("arm.tar", lambda entries: tar_bytes(entries, compression="")),
    ("arm.7z", seven_zip_bytes),
    ("arm.rar", rar_bytes),
]


class TestOpening:
    @pytest.mark.parametrize(
        ("name", "build"), INNER_FORMATS, ids=[name for name, _ in INNER_FORMATS]
    )
    def test_opens_an_inner_archive_as_a_folder(
        self, tmp_path, workspaces, name, build
    ) -> None:
        inner = build({"v2/arm.stl": b"solid arm"})

        with _view(tmp_path, workspaces, {"parts/" + name: inner}) as view:
            assert _members(view) == {f"parts/{name}/v2/arm.stl": b"solid arm"}
            assert view.expanded == (ExpandedArchive(f"parts/{name}", 2),)

    def test_keeps_the_files_beside_an_inner_archive(
        self, tmp_path, workspaces
    ) -> None:
        entries = {
            "top.stl": b"solid top",
            "parts/arm.zip": zip_bytes({"arm.stl": b"solid arm"}),
            "readme.txt": b"notes",
        }

        with _view(tmp_path, workspaces, entries) as view:
            assert _members(view) == {
                "top.stl": b"solid top",
                "parts/arm.zip/arm.stl": b"solid arm",
                "readme.txt": b"notes",
            }

    def test_resumes_each_directory_in_review_order(self, tmp_path, workspaces) -> None:
        entries = {
            "first.stl": b"1",
            "kit.zip": zip_bytes(
                {
                    "base.stl": b"2",
                    "arm.zip": zip_bytes({"joint.stl": b"3"}),
                    "cap.stl": b"4",
                }
            ),
            "last.stl": b"5",
        }

        with _view(tmp_path, workspaces, entries) as view:
            assert list(_members(view).items()) == [
                ("first.stl", b"1"),
                ("kit.zip/base.stl", b"2"),
                ("kit.zip/arm.zip/joint.stl", b"3"),
                ("kit.zip/cap.stl", b"4"),
                ("last.stl", b"5"),
            ]

    def test_sibling_archives_share_a_bounded_descriptor_budget(
        self, tmp_path, workspaces
    ) -> None:
        inner = zip_bytes({"part.stl": b"solid"})
        outer = tmp_path / "bundle.zip"
        outer.write_bytes(zip_bytes({f"{i}.zip": inner for i in range(20)}))
        before = len(os.listdir("/proc/self/fd"))
        counts: list[int] = []

        def sample() -> None:
            counts.append(len(os.listdir("/proc/self/fd")) - before)

        with nested_view(
            outer, limits=_limits(layers=2), workspace=workspaces, on_chunk=sample
        ) as view:
            assert len(_members(view)) == 20
            # Two active layers, a temporary output and room for staging I/O.
            assert max(counts) <= 5

    def test_rejects_an_unsafe_flat_archive_before_staging(
        self, tmp_path, workspaces
    ) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_unsafe_entry"):
            with _view(tmp_path, workspaces, {"part.stl": b"ok", "../x.stl": b"x"}):
                pytest.fail("unsafe archive accepted")
        assert workspaces.requested == []

    def test_opens_mixed_formats_through_layer_three(
        self, tmp_path, workspaces
    ) -> None:
        layer3 = seven_zip_bytes({"v2/hand.stl": b"solid hand"})
        layer2 = rar_bytes({"arm.stl": b"solid arm", "hand.7z": layer3})

        with _view(tmp_path, workspaces, {"parts/arm.rar": layer2}) as view:
            assert _members(view) == {
                "parts/arm.rar/arm.stl": b"solid arm",
                "parts/arm.rar/hand.7z/v2/hand.stl": b"solid hand",
            }
            assert view.expanded == (
                ExpandedArchive("parts/arm.rar", 2),
                ExpandedArchive("parts/arm.rar/hand.7z", 3),
            )

    def test_opens_a_compressed_tar_inside_a_zip_inside_the_upload(
        self, tmp_path, workspaces
    ) -> None:
        layer3 = tar_bytes({"leg.stl": b"solid leg"})
        layer2 = zip_bytes({"legs/leg.tar.gz": layer3})

        with _view(tmp_path, workspaces, {"kit.zip": layer2}) as view:
            assert _members(view) == {"kit.zip/legs/leg.tar.gz/leg.stl": b"solid leg"}

    def test_is_the_uploaded_zip_without_inner_archives(
        self, tmp_path, workspaces
    ) -> None:
        with _view(tmp_path, workspaces, {"part.stl": b"solid"}) as view:
            assert view.path == tmp_path / "bundle.zip"
            assert workspaces.requested == []

    def test_builds_identical_bytes_every_time(self, tmp_path, workspaces) -> None:
        entries = {
            "a.stl": b"solid a",
            "b.7z": seven_zip_bytes({"b.stl": b"solid b"}),
            "c.zip": zip_bytes({"c.stl": b"solid c"}),
        }
        digests = []
        for attempt in range(2):
            directory = tmp_path / f"attempt-{attempt}"
            directory.mkdir()
            with _view(directory, workspaces, entries) as view:
                digests.append(hashlib.sha256(view.path.read_bytes()).hexdigest())

        assert digests[0] == digests[1]

    def test_releases_every_workspace_on_exit(self, tmp_path, workspaces) -> None:
        layer2 = zip_bytes({"b.7z": seven_zip_bytes({"b.stl": b"solid b"})})

        with _view(tmp_path, workspaces, {"a.zip": layer2}):
            pass

        assert workspaces.open == set()

    def test_releases_inner_workspaces_before_the_view_is_used(
        self, tmp_path, workspaces
    ) -> None:
        layer2 = zip_bytes({"b.7z": seven_zip_bytes({"b.stl": b"solid b"})})

        with _view(tmp_path, workspaces, {"a.zip": layer2}) as view:
            assert workspaces.open == {view.path.parent}


class TestLayers:
    def test_skips_a_fourth_layer(self, tmp_path, workspaces) -> None:
        layer4 = zip_bytes({"deep.stl": b"solid deep"})
        layer3 = zip_bytes({"three.stl": b"solid 3", "four.zip": layer4})
        layer2 = zip_bytes({"two.stl": b"solid 2", "three.zip": layer3})

        with _view(tmp_path, workspaces, {"two.zip": layer2}) as view:
            assert view.skipped == (
                SkippedArchive(
                    "two.zip/three.zip/four.zip",
                    4,
                    len(layer4),
                    ArchiveSkipReason.LAYER_LIMIT,
                ),
            )
            assert _members(view) == {
                "two.zip/two.stl": b"solid 2",
                "two.zip/three.zip/three.stl": b"solid 3",
            }

    @pytest.mark.parametrize(
        ("layers", "opened", "skipped"),
        [
            pytest.param(1, [], {"two.zip": 2}, id="upload-only"),
            pytest.param(2, ["two.zip"], {"two.zip/three.zip": 3}, id="two"),
            pytest.param(
                4,
                ["two.zip", "two.zip/three.zip", "two.zip/three.zip/four.zip"],
                {},
                id="four",
            ),
        ],
    )
    def test_opens_archives_up_to_the_configured_layer(
        self, tmp_path, workspaces, layers, opened, skipped
    ) -> None:
        layer4 = zip_bytes({"deep.stl": b"solid deep"})
        layer3 = zip_bytes({"four.zip": layer4})
        layer2 = zip_bytes({"three.zip": layer3})

        with _view(
            tmp_path, workspaces, {"two.zip": layer2}, _limits(layers=layers)
        ) as view:
            assert [archive.path for archive in view.expanded] == opened
            assert {archive.path: archive.layer for archive in view.skipped} == skipped
            assert all(
                archive.reason is ArchiveSkipReason.LAYER_LIMIT
                for archive in view.skipped
            )

    def test_keeps_a_skipped_archive_out_of_the_view(
        self, tmp_path, workspaces
    ) -> None:
        entries = {
            "open.zip": zip_bytes({"a.stl": b"solid a"}),
            "locked.7z": seven_zip_bytes({"b.stl": b"solid b"}, password="secret"),
        }

        with _view(tmp_path, workspaces, entries) as view:
            assert set(_members(view)) == {"open.zip/a.stl"}


class TestSkipReasons:
    def test_skips_an_encrypted_7z(self, tmp_path, workspaces) -> None:
        locked = seven_zip_bytes({"b.stl": b"solid b"}, password="secret")

        with _view(tmp_path, workspaces, {"b.7z": locked}) as view:
            assert _skipped(view) == {"b.7z": ArchiveSkipReason.ENCRYPTED}

    def test_skips_a_zip_with_an_encrypted_member(self, tmp_path, workspaces) -> None:
        locked = encrypted_zip_bytes({"b.stl": b"solid b"})

        with _view(tmp_path, workspaces, {"b.zip": locked}) as view:
            assert _skipped(view) == {"b.zip": ArchiveSkipReason.ENCRYPTED}

    def test_skips_an_inner_archive_encrypted_by_the_upload(
        self, tmp_path, workspaces
    ) -> None:
        outer = tmp_path / "bundle.zip"
        outer.write_bytes(
            encrypted_zip_bytes({"b.tar": tar_bytes({"b.stl": b"x"}, compression="")})
        )

        with nested_view(
            outer, limits=_limits(), workspace=workspaces, on_chunk=lambda: None
        ) as view:
            assert _skipped(view) == {"b.tar": ArchiveSkipReason.ENCRYPTED}

    @pytest.mark.parametrize(
        ("name", "data"),
        [
            pytest.param("b.7z", b"7z\xbc\xaf\x27\x1cbroken", id="7z"),
            pytest.param("b.zip", b"PK\x03\x04broken", id="zip"),
            pytest.param("b.rar", b"Rar!\x1a\x07\x00broken", id="rar"),
            pytest.param("b.tar.gz", b"\x1f\x8bbroken", id="tar-gz"),
        ],
    )
    def test_skips_a_damaged_archive(self, tmp_path, workspaces, name, data) -> None:
        entries = {name: data, "ok.zip": zip_bytes({"ok.stl": b"solid ok"})}

        with _view(tmp_path, workspaces, entries) as view:
            assert _skipped(view) == {name: ArchiveSkipReason.CORRUPT}
            assert set(_members(view)) == {"ok.zip/ok.stl"}

    def test_skips_a_zip_whose_member_fails_its_checksum(
        self, tmp_path, workspaces
    ) -> None:
        inner = bytearray(zip_bytes({"b.stl": b"solid original"}, compress=False))
        position = inner.find(b"original")
        inner[position] = ord("O")

        with _view(tmp_path, workspaces, {"b.zip": bytes(inner)}) as view:
            assert _skipped(view) == {"b.zip": ArchiveSkipReason.CORRUPT}

    @pytest.mark.parametrize(
        "name", ["notes.zst", "pack.tar.zst", "pack.cab", "pack.gz", "pack.lzh"]
    )
    def test_skips_an_archive_format_it_cannot_open(
        self, tmp_path, workspaces, name
    ) -> None:
        with _view(tmp_path, workspaces, {name: b"payload"}) as view:
            assert _skipped(view) == {name: ArchiveSkipReason.UNSUPPORTED_FORMAT}

    def test_skips_an_archive_whose_extractor_is_unavailable(
        self, tmp_path, workspaces, monkeypatch
    ) -> None:
        def unavailable(_source: Path, _writer: object) -> None:
            raise ArchivePolicyError("archive_format_unavailable")

        monkeypatch.setitem(archive_formats._READERS, ArchiveFormat.RAR, unavailable)
        entries = {
            "b.rar": rar_bytes({"b.stl": b"solid b"}),
            "c.zip": zip_bytes({"c.stl": b"solid c"}),
        }

        with _view(tmp_path, workspaces, entries) as view:
            assert _skipped(view) == {"b.rar": ArchiveSkipReason.FORMAT_UNAVAILABLE}
            assert set(_members(view)) == {"c.zip/c.stl"}

    def test_skips_an_archive_holding_an_unsafe_path(
        self, tmp_path, workspaces
    ) -> None:
        inner = tar_bytes({"../escape.stl": b"solid"})

        with _view(tmp_path, workspaces, {"b.tar.gz": inner}) as view:
            assert _skipped(view) == {"b.tar.gz": ArchiveSkipReason.UNSAFE_ENTRY}

    def test_skips_an_archive_holding_a_control_character(
        self, tmp_path, workspaces
    ) -> None:
        inner = tar_bytes({"part\x1b.stl": b"solid"})

        with _view(tmp_path, workspaces, {"b.tar.gz": inner}) as view:
            assert _skipped(view) == {"b.tar.gz": ArchiveSkipReason.UNSAFE_ENTRY}

    def test_never_materializes_a_link(self, tmp_path, workspaces) -> None:
        inner = tar_bytes({"a.stl": b"solid"}, links={"secret.stl": "/etc/passwd"})

        with _view(tmp_path, workspaces, {"b.tar.gz": inner}) as view:
            assert set(_members(view)) == {"b.tar.gz/a.stl"}

    def test_skips_an_archive_whose_paths_collide_with_the_upload(
        self, tmp_path, workspaces
    ) -> None:
        entries = {
            "b.zip/a.stl": b"solid outer",
            "b.zip": zip_bytes({"A.stl": b"solid inner"}),
            "c.zip": zip_bytes({"c.stl": b"solid c"}),
        }

        with _view(tmp_path, workspaces, entries) as view:
            assert _skipped(view) == {"b.zip": ArchiveSkipReason.DUPLICATE_ENTRY}
            assert _members(view) == {
                "b.zip/a.stl": b"solid outer",
                "c.zip/c.stl": b"solid c",
            }

    def test_maps_every_archive_refusal_to_a_reason(self) -> None:
        codes = {
            "archive_encrypted",
            "archive_invalid",
            "archive_format_unavailable",
            "archive_too_many_entries",
            "archive_too_large",
            "archive_entry_too_large",
            "archive_path_too_deep",
            "archive_unsafe_entry",
            "archive_duplicate_entry",
        }

        assert {skip_reason(ArchivePolicyError(code)) for code in codes} <= set(
            ArchiveSkipReason
        )

    def test_refuses_an_unknown_refusal_code(self) -> None:
        with pytest.raises(KeyError):
            skip_reason(ArchivePolicyError("archive_surprise"))


def _limited(**overrides: int) -> NestedLimits:
    values = {
        "max_entries": ARCHIVE.max_entries,
        "max_entry_bytes": ARCHIVE.max_entry_bytes,
        "max_total_bytes": ARCHIVE.max_total_bytes,
        "max_central_directory_bytes": ARCHIVE.max_central_directory_bytes,
        "max_path_bytes": ARCHIVE.max_path_bytes,
        "max_depth": ARCHIVE.max_depth,
    }
    values.update(overrides)
    return _limits(archive=ArchiveLimits(**values))


class TestSharedLimits:
    @pytest.mark.parametrize(
        ("max_entries", "opened"),
        [pytest.param(5, True, id="at-limit"), pytest.param(4, False, id="one-over")],
    )
    def test_counts_entries_across_every_layer(
        self, tmp_path, workspaces, max_entries, opened
    ) -> None:
        # The upload holds two entries and the inner archive three: five in all.
        inner = zip_bytes({f"{index}.stl": b"s" for index in range(3)})
        entries = {"top.stl": b"solid", "b.zip": inner}

        with _view(
            tmp_path, workspaces, entries, _limited(max_entries=max_entries)
        ) as view:
            assert bool(view.expanded) is opened
            if not opened:
                assert _skipped(view) == {"b.zip": ArchiveSkipReason.TOO_MANY_ENTRIES}

    @pytest.mark.parametrize(
        ("spare", "opened"),
        [pytest.param(0, True, id="at-limit"), pytest.param(-1, False, id="one-over")],
    )
    def test_counts_inflated_bytes_across_every_layer(
        self, tmp_path, workspaces, spare, opened
    ) -> None:
        inner = zip_bytes({"b.stl": b"x" * 100})
        entries = {"top.stl": b"y" * 50, "b.zip": inner}
        total = 50 + len(inner) + 100 + spare

        with _view(
            tmp_path, workspaces, entries, _limited(max_total_bytes=total)
        ) as view:
            assert bool(view.expanded) is opened
            if not opened:
                assert _skipped(view) == {"b.zip": ArchiveSkipReason.TOO_LARGE}

    def test_skips_an_archive_with_too_many_entries_of_its_own(
        self, tmp_path, workspaces
    ) -> None:
        inner = zip_bytes({f"{index}.stl": b"s" for index in range(6)})

        with _view(
            tmp_path, workspaces, {"b.zip": inner}, _limited(max_entries=5)
        ) as view:
            assert _skipped(view) == {"b.zip": ArchiveSkipReason.TOO_MANY_ENTRIES}

    def test_frees_a_refused_archive_share_for_its_siblings(
        self, tmp_path, workspaces
    ) -> None:
        # The first inner archive is planned, then fails its checksum while being
        # copied; the second only fits if the first one's share was returned.
        damaged = bytearray(zip_bytes({"a.stl": b"solid aaaa"}, compress=False))
        damaged[damaged.find(b"aaaa")] = ord("b")
        entries = {
            "a.zip": bytes(damaged),
            "b.zip": zip_bytes({"b.stl": b"solid b"}),
        }

        with _view(tmp_path, workspaces, entries, _limited(max_entries=3)) as view:
            assert _skipped(view) == {"a.zip": ArchiveSkipReason.CORRUPT}
            assert set(_members(view)) == {"b.zip/b.stl"}

    @pytest.mark.parametrize(
        ("max_depth", "opened"),
        [pytest.param(3, True, id="at-limit"), pytest.param(2, False, id="one-over")],
    )
    def test_limits_folder_depth_across_layers(
        self, tmp_path, workspaces, max_depth, opened
    ) -> None:
        # ``a/b.zip/c/d.stl`` has four parts: a depth of three folders.
        inner = zip_bytes({"c/d.stl": b"solid"})

        with _view(
            tmp_path, workspaces, {"a/b.zip": inner}, _limited(max_depth=max_depth)
        ) as view:
            assert bool(view.expanded) is opened
            if not opened:
                assert _skipped(view) == {"a/b.zip": ArchiveSkipReason.PATH_TOO_DEEP}

    @pytest.mark.parametrize(
        ("spare", "opened"),
        [pytest.param(0, True, id="at-limit"), pytest.param(-1, False, id="one-over")],
    )
    def test_limits_full_path_length_across_layers(
        self, tmp_path, workspaces, spare, opened
    ) -> None:
        member = "m" * 20 + ".stl"
        full = f"b.zip/{member}"
        inner = zip_bytes({member: b"solid"})

        with _view(
            tmp_path,
            workspaces,
            {"b.zip": inner},
            _limited(max_path_bytes=len(full) + spare),
        ) as view:
            assert bool(view.expanded) is opened
            if not opened:
                assert _skipped(view) == {"b.zip": ArchiveSkipReason.PATH_TOO_DEEP}

    def test_layer_setting_does_not_lift_the_entry_limit(
        self, tmp_path, workspaces
    ) -> None:
        inner = zip_bytes({f"{index}.stl": b"s" for index in range(6)})
        limits = NestedLimits(
            archive=_limited(max_entries=5).archive, layers=8, compression_ratio=200
        )

        with _view(tmp_path, workspaces, {"b.zip": inner}, limits) as view:
            assert _skipped(view) == {"b.zip": ArchiveSkipReason.TOO_MANY_ENTRIES}

    def test_refuses_the_upload_itself_over_a_limit(self, tmp_path, workspaces) -> None:
        entries = {f"{index}.stl": b"s" for index in range(6)}

        with pytest.raises(ArchivePolicyError, match="archive_too_many_entries"):
            with _view(tmp_path, workspaces, entries, _limited(max_entries=5)):
                pass


class TestCompressionRatio:
    def test_skips_an_archive_that_inflates_past_the_ratio(
        self, tmp_path, workspaces
    ) -> None:
        bomb = zip_bytes({"zeros.stl": bytes(2 << 20)})

        with _view(tmp_path, workspaces, {"bomb.zip": bomb}) as view:
            assert _skipped(view) == {"bomb.zip": ArchiveSkipReason.COMPRESSION_RATIO}

    def test_opens_the_same_archive_under_a_higher_ratio(
        self, tmp_path, workspaces
    ) -> None:
        bomb = zip_bytes({"zeros.stl": bytes(2 << 20)})

        with _view(
            tmp_path, workspaces, {"bomb.zip": bomb}, _limits(ratio=100_000)
        ) as view:
            assert [archive.path for archive in view.expanded] == ["bomb.zip"]

    def test_ignores_the_ratio_for_a_small_archive(self, tmp_path, workspaces) -> None:
        small = zip_bytes({"zeros.stl": bytes(1 << 20)})

        with _view(tmp_path, workspaces, {"small.zip": small}) as view:
            assert [archive.path for archive in view.expanded] == ["small.zip"]

    def test_layer_setting_does_not_lift_the_ratio(self, tmp_path, workspaces) -> None:
        bomb = zip_bytes({"zeros.stl": bytes(2 << 20)})

        with _view(tmp_path, workspaces, {"bomb.zip": bomb}, _limits(layers=8)) as view:
            assert _skipped(view) == {"bomb.zip": ArchiveSkipReason.COMPRESSION_RATIO}
