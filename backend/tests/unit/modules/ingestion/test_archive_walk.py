"""Reading the models inside an archive, and the archives inside it, in place.

A Library source indexes archived models from this walk (#696): it must find
every wanted member at every opened layer with its exact size and SHA-256,
never write a model member anywhere, and skip just the part a limit, a
password or damage refuses. The limits apply per archive and across every
opened layer together, at their boundaries.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from printstash_core.files.archives import ArchiveLimits, ArchivePolicyError

from app.db.models.types import ArchiveSkipReason
from app.modules.ingestion import archive_walk
from app.modules.ingestion.archive_formats import ArchiveFormat
from app.modules.ingestion.archive_walk import (
    ArchiveContents,
    MemberNotFound,
    RefusedArchive,
)
from app.modules.ingestion.nested_archives import NestedLimits
from tests.factories.content import (
    encrypted_zip_bytes,
    rar_bytes,
    seven_zip_bytes,
    tar_bytes,
    zip_bytes,
)

ARCHIVE = ArchiveLimits(
    max_entries=20,
    max_entry_bytes=1 << 22,
    max_total_bytes=1 << 23,
    max_central_directory_bytes=1 << 20,
    max_path_bytes=128,
    max_depth=6,
)
LIMITS = NestedLimits(archive=ARCHIVE, layers=3, compression_ratio=100)


def _limits(*, layers: int = 3, ratio: int = 100, **archive) -> NestedLimits:
    fields = {**ARCHIVE.__dict__, **archive}
    return NestedLimits(
        archive=ArchiveLimits(**fields), layers=layers, compression_ratio=ratio
    )


def _wanted(name: str) -> bool:
    return name.endswith(".stl")


class _Workspaces:
    """Scratch windows handed out, and whether each was given back."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.opened: list[Path] = []
        self.open_now = 0

    @contextmanager
    def __call__(self, max_bytes: int) -> Iterator[Path]:
        directory = self.root / f"window-{len(self.opened)}"
        directory.mkdir()
        self.opened.append(directory)
        self.open_now += 1
        try:
            yield directory
        finally:
            for child in directory.iterdir():
                child.unlink()
            directory.rmdir()
            self.open_now -= 1


@pytest.fixture
def workspaces(tmp_path: Path) -> _Workspaces:
    root = tmp_path / "scratch"
    root.mkdir()
    return _Workspaces(root)


def _walk(
    tmp_path: Path,
    data: bytes,
    workspaces: _Workspaces,
    *,
    archive: ArchiveFormat = ArchiveFormat.ZIP,
    limits: NestedLimits = LIMITS,
) -> ArchiveContents | RefusedArchive:
    path = tmp_path / f"outer.{archive.value}"
    path.write_bytes(data)
    return archive_walk.walk_members(
        path,
        archive,
        limits=limits,
        wanted=_wanted,
        workspace=workspaces,
        on_chunk=lambda: None,
    )


def _contents(result) -> ArchiveContents:
    assert isinstance(result, ArchiveContents), result
    return result


def _skips(result) -> set[tuple[str, int, ArchiveSkipReason]]:
    return {(skip.path, skip.layer, skip.reason) for skip in _contents(result).skipped}


def _nest() -> bytes:
    """zip (1) → rar (2) → 7z (3) → tar (4), one model per layer."""
    layer4 = tar_bytes({"l4.stl": b"solid four"})
    layer3 = seven_zip_bytes({"l3.stl": b"solid three", "deep.tar.gz": layer4})
    layer2 = rar_bytes({"l2.stl": b"solid two", "in/l3.7z": layer3})
    return zip_bytes({"l1.stl": b"solid one", "parts/l2.rar": layer2, "x.txt": b"x"})


class TestFinding:
    def test_finds_each_wanted_member_with_its_identity(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        result = _contents(_walk(tmp_path, _nest(), workspaces))

        assert {(m.chain, m.size, m.sha256) for m in result.members} == {
            (("l1.stl",), 9, hashlib.sha256(b"solid one").hexdigest()),
            (("parts/l2.rar", "l2.stl"), 9, hashlib.sha256(b"solid two").hexdigest()),
            (
                ("parts/l2.rar", "in/l3.7z", "l3.stl"),
                11,
                hashlib.sha256(b"solid three").hexdigest(),
            ),
        }
        assert {m.path for m in result.members} >= {"parts/l2.rar/in/l3.7z/l3.stl"}

    def test_skips_an_archive_past_the_layer_limit(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        result = _walk(tmp_path, _nest(), workspaces)

        assert _skips(result) == {
            ("parts/l2.rar/in/l3.7z/deep.tar.gz", 4, ArchiveSkipReason.LAYER_LIMIT)
        }

    @pytest.mark.parametrize("layers", [1, 2, 4])
    def test_opens_exactly_as_many_layers_as_configured(
        self, tmp_path: Path, workspaces: _Workspaces, layers: int
    ) -> None:
        result = _contents(
            _walk(tmp_path, _nest(), workspaces, limits=_limits(layers=layers))
        )

        assert max(len(member.chain) for member in result.members) == layers
        assert len(result.members) == layers

    @pytest.mark.parametrize(
        ("archive", "build"),
        [
            (ArchiveFormat.ZIP, zip_bytes),
            (ArchiveFormat.SEVEN_ZIP, seven_zip_bytes),
            (ArchiveFormat.RAR, rar_bytes),
            (ArchiveFormat.TAR, tar_bytes),
        ],
        ids=lambda value: getattr(value, "value", ""),
    )
    def test_reads_each_format_as_the_outer_archive(
        self, tmp_path: Path, workspaces: _Workspaces, archive, build
    ) -> None:
        result = _contents(
            _walk(tmp_path, build({"a/b.stl": b"solid b"}), workspaces, archive=archive)
        )

        assert [member.chain for member in result.members] == [("a/b.stl",)]

    def test_spills_only_inner_archives_to_scratch(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        _walk(tmp_path, _nest(), workspaces)

        # Only the two inner archives opened (rar, 7z) were ever spilled.
        assert len(workspaces.opened) == 2
        assert workspaces.open_now == 0
        assert not any(path.exists() for path in workspaces.opened)

    def test_names_a_backslash_member_with_slashes(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        assert archive_walk.member_name("a\\b\\c.stl") == "a/b/c.stl"


class TestSkips:
    def test_an_encrypted_entry_skips_only_itself(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        inner = encrypted_zip_bytes({"secret.stl": b"solid secret"})
        result = _walk(
            tmp_path,
            zip_bytes({"locked.zip": inner, "open.stl": b"solid open"}),
            workspaces,
        )

        assert [m.chain for m in _contents(result).members] == [("open.stl",)]
        assert _skips(result) == {
            ("locked.zip/secret.stl", 2, ArchiveSkipReason.ENCRYPTED)
        }

    def test_skips_an_encrypted_inner_archive(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        inner = seven_zip_bytes({"secret.stl": b"solid s"}, password="pw")
        result = _walk(
            tmp_path, zip_bytes({"locked.7z": inner, "ok.stl": b"solid ok"}), workspaces
        )

        assert _skips(result) == {("locked.7z", 2, ArchiveSkipReason.ENCRYPTED)}

    def test_refuses_an_outer_archive_that_is_encrypted_whole(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        data = seven_zip_bytes({"secret.stl": b"solid s"}, password="pw")

        result = _walk(tmp_path, data, workspaces, archive=ArchiveFormat.SEVEN_ZIP)

        assert result == RefusedArchive(ArchiveSkipReason.ENCRYPTED)

    def test_refuses_a_damaged_outer_archive(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        result = _walk(tmp_path, b"PK\x03\x04" + b"\0" * 40, workspaces)

        assert result == RefusedArchive(ArchiveSkipReason.CORRUPT)

    def test_reports_an_archive_format_it_cannot_open(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        result = _walk(
            tmp_path, zip_bytes({"p.zst": b"z", "ok.stl": b"solid z"}), workspaces
        )

        assert _skips(result) == {("p.zst", 2, ArchiveSkipReason.UNSUPPORTED_FORMAT)}

    def test_skips_a_path_past_the_depth_limit_inside_an_inner_archive(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        inner = zip_bytes({"b/c.stl": b"solid deep"})
        data = zip_bytes({"a/in.zip": inner, "ok.stl": b"solid ok"})

        result = _walk(tmp_path, data, workspaces, limits=_limits(max_depth=2))
        boundary = _walk(tmp_path, data, workspaces, limits=_limits(max_depth=3))

        assert _skips(result) == {
            ("a/in.zip/b/c.stl", 2, ArchiveSkipReason.PATH_TOO_DEEP)
        }
        assert len(_contents(boundary).members) == 2

    def test_skips_a_path_over_the_byte_limit(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        name = "n" * 20 + ".stl"
        data = zip_bytes({"in.zip": zip_bytes({name: b"solid n"})})

        over = _walk(tmp_path, data, workspaces, limits=_limits(max_path_bytes=30))
        at = _walk(tmp_path, data, workspaces, limits=_limits(max_path_bytes=31))

        assert _skips(over) == {(f"in.zip/{name}", 2, ArchiveSkipReason.PATH_TOO_DEEP)}
        assert [m.path for m in _contents(at).members] == [f"in.zip/{name}"]

    def test_skips_a_member_whose_path_repeats_another_ignoring_case(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        data = zip_bytes(
            {"A.zip": zip_bytes({"x.stl": b"solid a"}), "a.zip/X.stl": b"solid b"}
        )

        result = _contents(_walk(tmp_path, data, workspaces))

        assert len(result.members) == 1
        assert {skip.reason for skip in result.skipped} == {
            ArchiveSkipReason.DUPLICATE_ENTRY
        }


class TestLimits:
    @pytest.mark.parametrize(("limit", "refused"), [(3, False), (2, True)])
    def test_the_entry_limit_counts_every_opened_layer(
        self, tmp_path: Path, workspaces: _Workspaces, limit: int, refused: bool
    ) -> None:
        # Outer: one model and one inner archive (2); inner: one model (1).
        data = zip_bytes(
            {"a.stl": b"solid a", "in.zip": zip_bytes({"b.stl": b"solid b"})}
        )

        result = _walk(tmp_path, data, workspaces, limits=_limits(max_entries=limit))

        if refused:
            assert _skips(result) == {("in.zip", 2, ArchiveSkipReason.TOO_MANY_ENTRIES)}
            assert [m.chain for m in _contents(result).members] == [("a.stl",)]
        else:
            assert len(_contents(result).members) == 2

    def test_refuses_an_outer_archive_over_the_entry_limit(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        data = zip_bytes({f"{i}.stl": b"solid" for i in range(3)})

        result = _walk(tmp_path, data, workspaces, limits=_limits(max_entries=2))

        assert result == RefusedArchive(ArchiveSkipReason.TOO_MANY_ENTRIES)

    @pytest.mark.parametrize(("extra", "refused"), [(0, False), (1, True)])
    def test_the_size_limit_counts_every_opened_layer(
        self, tmp_path: Path, workspaces: _Workspaces, extra: int, refused: bool
    ) -> None:
        inner = zip_bytes({"b.stl": b"b" * 100})
        data = zip_bytes({"a.stl": b"a" * 100, "in.zip": inner})
        total = 100 + len(inner) + 100

        result = _walk(
            tmp_path,
            data,
            workspaces,
            limits=_limits(max_total_bytes=total - extra),
        )

        if refused:
            assert _skips(result) == {("in.zip", 2, ArchiveSkipReason.TOO_LARGE)}
        else:
            assert len(_contents(result).members) == 2

    def test_skips_an_inner_archive_over_the_compression_ratio(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        bomb = zip_bytes({"bomb.stl": b"\0" * (2 * 1024 * 1024)})
        data = zip_bytes({"bomb.zip": bomb, "ok.stl": b"solid ok"}, compress=False)

        result = _walk(tmp_path, data, workspaces, limits=_limits(ratio=10))

        assert _skips(result) == {("bomb.zip", 2, ArchiveSkipReason.COMPRESSION_RATIO)}
        assert [m.chain for m in _contents(result).members] == [("ok.stl",)]

    def test_does_not_judge_the_ratio_of_a_small_archive(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        data = zip_bytes({"zeros.stl": b"\0" * (512 * 1024)})

        result = _walk(tmp_path, data, workspaces, limits=_limits(ratio=2))

        assert len(_contents(result).members) == 1

    def test_a_skipped_inner_archive_gives_its_budget_back(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        # The damaged inner archive is counted, then refused; its sibling
        # must still fit in the entry limit it would otherwise have used.
        intact = zip_bytes({"x.stl": b"solid x", "y.stl": b"solid y"}, compress=False)
        damaged = intact.replace(b"solid y", b"solid q")
        assert damaged != intact
        data = zip_bytes(
            {"bad.zip": damaged, "good.zip": zip_bytes({"g.stl": b"solid g"})},
            compress=False,
        )

        # outer 2 + bad 2 = 4 admitted; bad is refused, then good's 1 fits.
        result = _walk(tmp_path, data, workspaces, limits=_limits(max_entries=4))

        assert [m.chain for m in _contents(result).members] == [("good.zip", "g.stl")]
        assert _skips(result) == {("bad.zip", 2, ArchiveSkipReason.CORRUPT)}


class TestExtracting:
    def _extract(self, tmp_path: Path, workspaces, chain, *, limits=LIMITS) -> bytes:
        source = tmp_path / "outer.zip"
        source.write_bytes(_nest())
        destination = tmp_path / "out.stl"
        archive_walk.extract_member(
            source,
            ArchiveFormat.ZIP,
            chain,
            destination,
            limits=limits,
            workspace=workspaces,
            on_chunk=lambda: None,
        )
        return destination.read_bytes()

    def test_extracts_one_member_through_each_layer(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        data = self._extract(
            tmp_path, workspaces, ("parts/l2.rar", "in/l3.7z", "l3.stl")
        )

        assert data == b"solid three"
        assert workspaces.open_now == 0

    @pytest.mark.parametrize(
        "chain",
        [
            ("parts/l2.rar", "missing.stl"),
            ("l1.stl", "inside.stl"),
            ("parts/l2.rar", "in/l3.7z", "deep.tar.gz", "l4.stl"),
            (),
        ],
        ids=["missing", "not-an-archive", "past-the-layer-limit", "empty"],
    )
    def test_a_chain_that_leads_nowhere_is_not_found(
        self, tmp_path: Path, workspaces: _Workspaces, chain
    ) -> None:
        with pytest.raises(MemberNotFound):
            self._extract(tmp_path, workspaces, chain)

        assert workspaces.open_now == 0

    def test_a_layer_over_the_limits_is_refused(
        self, tmp_path: Path, workspaces: _Workspaces
    ) -> None:
        with pytest.raises(ArchivePolicyError):
            self._extract(
                tmp_path, workspaces, ("l1.stl",), limits=_limits(max_entries=1)
            )


class TestConfiguredLimits:
    def test_reads_the_archive_limits_from_settings(self, monkeypatch) -> None:
        from app.core.config import _overlay

        monkeypatch.setitem(_overlay, "max_archive_layers", 5)
        monkeypatch.setitem(_overlay, "max_archive_compression_ratio", 42)
        monkeypatch.setitem(_overlay, "max_archive_entries", 7)

        limits = archive_walk.configured_limits()

        assert (limits.layers, limits.compression_ratio) == (5, 42)
        assert limits.archive.max_entries == 7
