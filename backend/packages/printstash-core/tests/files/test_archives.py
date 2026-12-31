"""Reading a user-uploaded ZIP without letting it decide where bytes land.

A model archive comes from Printables, MakerWorld, or a browser upload — never
from PrintStash — and every field inside it is chosen by whoever built it: entry
names, declared sizes, entry count, nesting depth. Extracting one naively is the
classic zip-slip: an entry named `../../../etc/cron.d/x` writes wherever the
process can reach.

So this module treats an archive as a manifest to be validated, and only then as
bytes to be copied. The refusals are the substance of the file:

**Names are refused, not sanitised.** Traversal, an absolute path, a Windows
drive prefix, a backslash separator — each is rejected rather than rewritten,
because a rewrite means guessing what the archive meant and every guess is a
place to be wrong. Unicode-normalised duplicates are refused too: `café.stl` in
NFC and NFD are one file on macOS and two on Linux, and accepting both would let
one entry overwrite the other during extraction.

**Every limit is enforced from the central directory first.** Entry count, per-
entry size, total uncompressed size, path length, and nesting depth are all
checked before anything is read, so a zip bomb is refused at inspection time
rather than discovered when the disk fills. The *declared* size is checked and
then the *actual* bytes are counted while streaming, because a ZIP header can lie.

**Only importable entries are staged.** A selection naming a `.txt` gets it
skipped rather than extracted, so a user cannot smuggle an arbitrary file into
the library by asking for it by name.
"""

from __future__ import annotations

import hashlib
import os
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from printstash_core.files import (
    ArchiveLimits,
    ArchivePolicyError,
    extract_selected,
    inspect_archive,
    safe_entry_name,
    safe_subdir,
    verify_archive_contents,
)

FILE_TYPES = {".stl": "stl", ".3mf": "3mf", ".gcode": "gcode"}
IMAGES = {".png", ".jpg"}


def _limits(**overrides: int) -> ArchiveLimits:
    values = {
        "max_entries": 100,
        "max_entry_bytes": 1024,
        "max_total_bytes": 4096,
        "max_central_directory_bytes": 4096,
        "max_path_bytes": 256,
        "max_depth": 32,
    }
    values.update(overrides)
    return ArchiveLimits(**values)


def _archive(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def _inspect(path: Path, **overrides: int) -> list:
    return inspect_archive(
        path,
        limits=_limits(**overrides),
        file_types=FILE_TYPES,
        image_suffixes=IMAGES,
    )


_ENTRY_NAMES = st.one_of(
    st.text(alphabet="ab./\\:C~ \u2024\u2025\uff0e\uff0f\x00\n", max_size=12),
    st.text(max_size=12),
)


class TestInspectArchive:
    def test_lists_a_supported_model_file_with_its_type(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"parts/a.stl": b"a"})

        entries = _inspect(path)

        assert [(entry.name, entry.file_type, entry.is_image) for entry in entries] == [
            ("parts/a.stl", "stl", False)
        ]

    def test_lists_an_image_without_a_file_type(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"preview.png": b"p"})

        entries = _inspect(path)

        # Images become thumbnails rather than library files, so they are listed
        # but carry no importable type.
        assert [(entry.name, entry.is_image) for entry in entries] == [
            ("preview.png", True)
        ]

    def test_omits_an_entry_that_is_neither(self, tmp_path: Path) -> None:
        path = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"a", "notes.txt": b"n", "b.stl": b"b"}
        )

        # A README is not something PrintStash can do anything with, and offering
        # it in the picker would invite a user to import it.
        assert [entry.name for entry in _inspect(path)] == ["a.stl", "b.stl"]

    def test_lists_documents_when_the_caller_accepts_them(self, tmp_path: Path) -> None:
        path = _archive(
            tmp_path / "bundle.zip", {"manual.pdf": b"pdf", "README.md": b"# Assembly"}
        )
        entries = inspect_archive(
            path,
            limits=_limits(),
            file_types=FILE_TYPES,
            image_suffixes=IMAGES,
            document_suffixes={".pdf", ".md"},
        )
        assert [
            (entry.name, entry.is_document, entry.file_type) for entry in entries
        ] == [("manual.pdf", True, None), ("README.md", True, None)]
        assert len({entry.entry_id for entry in entries}) == 2

    def test_lists_omitted_entries_for_explicit_review(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"ignored.exe": b"data"})
        entries = inspect_archive(
            path,
            limits=_limits(),
            file_types=FILE_TYPES,
            image_suffixes=IMAGES,
            include_unsupported=True,
        )
        assert [
            (entry.name, entry.file_type, entry.is_image, entry.is_document)
            for entry in entries
        ] == [("ignored.exe", None, False, False)]

    def test_refuses_traversal_in_a_document(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"../manual.pdf": b"pdf"})
        with pytest.raises(ArchivePolicyError, match="archive_unsafe_entry"):
            inspect_archive(
                path,
                limits=_limits(),
                file_types=FILE_TYPES,
                image_suffixes=IMAGES,
                document_suffixes={".pdf"},
                include_unsupported=True,
            )

    def test_gives_each_entry_a_stable_identifier(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"parts/a.stl": b"a"})

        entries = _inspect(path)

        # The id is what a selection refers to across the two requests that
        # inspect and then import, so it has to be derivable from the archive
        # rather than from list position.
        assert all(entry.entry_id.count(":") == 2 for entry in entries)

    def test_returns_nothing_for_an_archive_with_no_usable_entries(
        self, tmp_path: Path
    ) -> None:
        path = _archive(tmp_path / "bundle.zip", {"notes.txt": b"n"})

        assert _inspect(path) == []

    @pytest.mark.parametrize(
        "name", ["../escape.stl", "/absolute.stl", "C:\\escape.stl"]
    )
    def test_refuses_an_entry_that_could_escape_the_extraction_root(
        self, tmp_path: Path, name: str
    ) -> None:
        path = _archive(tmp_path / "unsafe.zip", {name: b"x"})

        # Refused rather than rewritten: a rewrite means guessing what the
        # archive meant, and every guess is a place to be wrong.
        with pytest.raises(ArchivePolicyError, match="archive_unsafe_entry"):
            _inspect(path)

    def test_refuses_two_entries_that_normalize_to_one_name(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "duplicates.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Caf\N{LATIN SMALL LETTER E WITH ACUTE}.stl", b"one")
            archive.writestr("Cafe\N{COMBINING ACUTE ACCENT}.STL", b"two")

        # NFC and NFD spellings are one file on macOS and two on Linux, and the
        # case differs as well. Accepting both would let one entry overwrite the
        # other during extraction, silently.
        with pytest.raises(ArchivePolicyError, match="archive_duplicate_entry"):
            _inspect(path)

    def test_refuses_one_path_written_with_both_separators(
        self, tmp_path: Path
    ) -> None:
        path = _archive(
            tmp_path / "separators.zip", {"parts/a.stl": b"one", "parts\\a.stl": b"two"}
        )

        with pytest.raises(ArchivePolicyError, match="archive_duplicate_entry"):
            _inspect(path)

    @pytest.mark.parametrize(
        "limit",
        [
            pytest.param({"max_entries": 1}, id="entries"),
            pytest.param({"max_entry_bytes": 4}, id="entry-bytes"),
            pytest.param({"max_total_bytes": 4}, id="total-bytes"),
            pytest.param({"max_path_bytes": len("a/b/c.stl")}, id="path-bytes"),
            pytest.param({"max_depth": 2}, id="depth"),
        ],
    )
    def test_accepts_an_archive_exactly_at_a_limit(
        self, tmp_path: Path, limit: dict[str, int]
    ) -> None:
        path = _archive(tmp_path / "edge.zip", {"a/b/c.stl": b"data"})

        assert [entry.name for entry in _inspect(path, **limit)] == ["a/b/c.stl"]

    def test_refuses_more_entries_than_the_limit(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "large.zip", {"a.stl": b"12", "b.stl": b"34"})

        with pytest.raises(ArchivePolicyError, match="archive_too_many_entries"):
            _inspect(path, max_entries=1)

    def test_refuses_more_total_bytes_than_the_limit(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "large.zip", {"a.stl": b"12", "b.stl": b"34"})

        # Checked from the central directory before anything is read, so a zip
        # bomb costs nothing to refuse.
        with pytest.raises(ArchivePolicyError, match="archive_too_large"):
            _inspect(path, max_total_bytes=3)

    def test_refuses_a_file_that_is_not_a_zip(self, tmp_path: Path) -> None:
        path = tmp_path / "invalid.zip"
        path.write_bytes(b"not a zip")

        # A truncated download or a mislabelled file must produce a named
        # provider error, not a `BadZipFile` traceback in the import job.
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _inspect(path)


class TestVerifyArchiveContents:
    def test_bounds_review_blocks_before_reporting_each_entry(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "bundle.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("a.stl", b"a" * (256 * 1024 + 1))
            archive.writestr("b.stl", b"b")
        limit = 512 * 1024
        events = []

        verify_archive_contents(
            path,
            _inspect(path, max_entry_bytes=limit, max_total_bytes=limit),
            max_entry_bytes=limit,
            on_chunk=lambda: events.append("chunk"),
            on_entry=lambda i, total: events.append((i, total)),
        )

        assert events == ["chunk", "chunk", (1, 2), "chunk", (2, 2)]
        assert list(tmp_path.iterdir()) == [path]

    def test_names_the_digest_of_each_importable_entry(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "set.zip", {"a.stl": b"a", "notes.xyz": b"b"})

        digests = verify_archive_contents(
            path,
            _inspect(path),
            max_entry_bytes=1024,
            on_chunk=lambda: None,
            on_entry=lambda _index, _total: None,
        )

        assert digests == {"a.stl": hashlib.sha256(b"a").hexdigest()}

    def test_cancellation_between_review_blocks_stops_before_progress(
        self, tmp_path: Path
    ) -> None:
        path = _archive(
            tmp_path / "bundle.zip", {"a.stl": bytes(512 * 1024), "b.stl": b"next"}
        )
        limit = 1024 * 1024
        chunks = 0

        class Cancelled(BaseException):
            pass

        def cancel_on_second_block() -> None:
            nonlocal chunks
            chunks += 1
            if chunks == 2:
                raise Cancelled

        with pytest.raises(Cancelled):
            verify_archive_contents(
                path,
                _inspect(path, max_entry_bytes=limit, max_total_bytes=limit),
                max_entry_bytes=limit,
                on_chunk=cancel_on_second_block,
                on_entry=lambda *_: pytest.fail("reported an unfinished entry"),
            )

        assert chunks == 2
        assert list(tmp_path.iterdir()) == [path]

    def test_decompresses_supported_files_before_review(self, tmp_path: Path) -> None:
        path = _archive(
            tmp_path / "bundle.zip",
            {
                "parts/a.stl": b"solid",
                "parts/b.gcode": b"G1 X1",
                "notes.txt": b"ignored",
            },
        )
        progress: list[tuple[int, int]] = []

        verify_archive_contents(
            path,
            _inspect(path),
            max_entry_bytes=1024,
            on_chunk=lambda: None,
            on_entry=lambda processed, total: progress.append((processed, total)),
        )

        assert progress == [(1, 2), (2, 2)]
        assert sorted(item.name for item in tmp_path.iterdir()) == ["bundle.zip"]

    def test_refuses_corrupt_entry_bytes(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"part.stl": b"solid"})
        entries = _inspect(path)
        path.write_bytes(path.read_bytes().replace(b"solid", b"other", 1))

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            verify_archive_contents(
                path,
                entries,
                max_entry_bytes=1024,
                on_chunk=lambda: None,
                on_entry=lambda _processed, _total: None,
            )

    def test_refuses_bytes_beyond_the_review_limit(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"part.stl": b"solid"})

        with pytest.raises(ArchivePolicyError, match="archive_entry_too_large"):
            verify_archive_contents(
                path,
                _inspect(path),
                max_entry_bytes=4,
                on_chunk=lambda: None,
                on_entry=lambda _processed, _total: None,
            )

    def test_refuses_an_entry_shorter_than_its_reviewed_size(
        self, tmp_path: Path
    ) -> None:
        path = _archive(tmp_path / "bundle.zip", {"part.stl": b"solid"})
        entries = _inspect(path)
        # The review manifest promised more bytes than the entry holds: the
        # archive changed or lied after inspection, so nothing is trusted.
        entries[0].size_bytes += 1

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            verify_archive_contents(
                path,
                entries,
                max_entry_bytes=1024,
                on_chunk=lambda: None,
                on_entry=lambda _processed, _total: None,
            )


class TestExtractSelected:
    def test_stages_the_bytes_of_a_selected_entry(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"a.stl": b"solid"})
        staging = tmp_path / "staging"

        extracted = extract_selected(
            path,
            ["a.stl"],
            staging_dir=staging,
            max_entry_bytes=1024,
            importable_suffixes=set(FILE_TYPES),
            name_factory=lambda suffix: f"fixed{suffix}",
        )

        assert extracted == [(staging / "fixed.stl", "a.stl")]
        assert extracted[0][0].read_bytes() == b"solid"

    def test_skips_a_selected_entry_that_is_not_importable(
        self, tmp_path: Path
    ) -> None:
        path = _archive(tmp_path / "bundle.zip", {"a.stl": b"solid", "notes.txt": b"n"})

        extracted = extract_selected(
            path,
            ["a.stl", "notes.txt"],
            staging_dir=tmp_path / "staging",
            max_entry_bytes=1024,
            importable_suffixes=set(FILE_TYPES),
            name_factory=lambda suffix: f"fixed{suffix}",
        )

        # The selection comes from the client. Extracting whatever it names
        # would let a user smuggle an arbitrary file into the library by asking
        # for it explicitly.
        assert [source for _staged, source in extracted] == ["a.stl"]

    def test_names_the_staged_file_from_the_factory_it_was_given(
        self, tmp_path: Path
    ) -> None:
        path = _archive(tmp_path / "bundle.zip", {"parts/a.stl": b"solid"})

        extracted = extract_selected(
            path,
            ["parts/a.stl"],
            staging_dir=tmp_path / "staging",
            max_entry_bytes=1024,
            importable_suffixes=set(FILE_TYPES),
            name_factory=lambda suffix: f"generated{suffix}",
        )

        # The archive's own name never reaches the filesystem: the caller
        # supplies an opaque staged name and keeps the original as metadata.
        assert extracted[0][0].name == "generated.stl"

    def test_refuses_a_digest_across_several_entries(self, tmp_path: Path) -> None:
        path = _archive(tmp_path / "bundle.zip", {"a.stl": b"a", "b.stl": b"b"})
        staging = tmp_path / "staging"

        with pytest.raises(ValueError, match="archive_digest_requires_single_entry"):
            extract_selected(
                path,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes=set(FILE_TYPES),
                digest=hashlib.sha256(),
            )

        assert not staging.exists()

    def test_stages_one_entry_from_an_already_open_archive(
        self, tmp_path: Path
    ) -> None:
        path = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        staging = tmp_path / "staging"
        staging.mkdir()
        digest = hashlib.sha256()

        with zipfile.ZipFile(path) as archive:
            extracted = extract_selected(
                archive,
                ["b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes=set(FILE_TYPES),
                name_factory=lambda suffix: f"staged{suffix}",
                digest=digest,
            )
            # The caller keeps ownership of an archive it handed in.
            assert archive.fp is not None

        assert extracted == [(staging / "staged.stl", "b.stl")]
        assert extracted[0][0].read_bytes() == b"second"
        assert digest.hexdigest() == hashlib.sha256(b"second").hexdigest()

    def test_stages_nothing_for_a_name_missing_from_an_open_archive(
        self, tmp_path: Path
    ) -> None:
        path = _archive(tmp_path / "bundle.zip", {"a.stl": b"first"})
        staging = tmp_path / "staging"
        staging.mkdir()

        with zipfile.ZipFile(path) as archive:
            extracted = extract_selected(
                archive,
                ["missing.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes=set(FILE_TYPES),
            )

        assert extracted == []
        assert list(staging.iterdir()) == []

    def test_skips_a_selected_directory_entry(self, tmp_path: Path) -> None:
        path = tmp_path / "bundle.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.mkdir("parts.stl")
            archive.writestr("parts.stl/a.stl", b"solid")
        staging = tmp_path / "staging"
        staging.mkdir()

        extracted = extract_selected(
            path,
            ["parts.stl/", "parts.stl/a.stl"],
            staging_dir=staging,
            max_entry_bytes=1024,
            importable_suffixes=set(FILE_TYPES),
            name_factory=lambda suffix: f"staged{suffix}",
        )

        assert extracted == [(staging / "staged.stl", "parts.stl/a.stl")]


class TestSafeEntryName:
    """The path check that stands between an upload and the rest of the disk."""

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("", id="empty"),
            pytest.param("dir/", id="trailing-slash"),
            pytest.param("dir\\", id="trailing-backslash"),
            pytest.param("/etc/passwd", id="absolute-posix"),
            pytest.param("\\windows\\system32", id="absolute-windows"),
            pytest.param("C:/secrets.txt", id="drive-letter"),
            pytest.param("../escape.stl", id="traversal"),
            pytest.param("a/../../escape.stl", id="traversal-mid-path"),
            pytest.param("..\\escape.stl", id="traversal-backslash"),
            pytest.param(".", id="the-directory-itself"),
        ],
    )
    def test_refuses_a_name_that_could_escape_the_staging_directory(
        self, name: str
    ) -> None:
        # Every one of these, joined to a staging path, resolves somewhere the
        # archive has no business writing.
        assert safe_entry_name(name) is False

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("part\n.stl", id="newline"),
            pytest.param("dir/\x1b[31mpart.stl", id="escape-sequence"),
            pytest.param("part\x00.stl", id="nul"),
            pytest.param("part\x7f.stl", id="delete"),
            pytest.param("part\x85.stl", id="c1-next-line"),
        ],
    )
    def test_refuses_a_name_holding_a_control_character(self, name: str) -> None:
        assert safe_entry_name(name) is False

    def test_accepts_a_name_in_another_script(self) -> None:
        assert safe_entry_name("piezas/brazo_ñ_日本.stl") is True

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("part.stl", id="root"),
            pytest.param("nested/part.stl", id="nested"),
            pytest.param("a/b/c/part.stl", id="deep"),
            pytest.param("nested\\part.stl", id="windows-separator"),
            pytest.param("with..dots.stl", id="dots-in-a-filename"),
        ],
    )
    def test_accepts_an_ordinary_relative_entry(self, name: str) -> None:
        # `with..dots.stl` is the interesting one: a substring `..` is not a
        # traversal, and rejecting it would break real slicer output.
        assert safe_entry_name(name) is True

    @settings(deadline=None)
    @given(name=_ENTRY_NAMES)
    def test_every_accepted_name_stays_inside_the_staging_directory(
        self, name: str
    ) -> None:
        inside = os.path.normpath("/staging/" + name.replace("\\", "/"))

        assert not safe_entry_name(name) or inside.startswith("/staging/")


class TestSafeSubdir:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("part.stl", "", id="root-is-empty"),
            pytest.param("nested/part.stl", "nested", id="one-level"),
            pytest.param("a/b/part.stl", "a/b", id="two-levels"),
            pytest.param("nested\\part.stl", "nested", id="windows-separator"),
        ],
    )
    def test_returns_the_posix_directory_part(self, name: str, expected: str) -> None:
        # The root case returns `""` rather than `"."`, because the caller joins
        # this onto a collection path and `"."` would become a literal directory.
        assert safe_subdir(name) == expected


class TestInspectArchiveLimits:
    def test_refuses_an_oversized_central_directory(self, tmp_path: Path) -> None:
        archive = _archive(
            tmp_path / "many.zip", {f"f{i}.stl": b"x" for i in range(40)}
        )

        # The central directory is read before any entry, so a bomb hidden there
        # has to be refused on its declared size alone.
        with pytest.raises(ArchivePolicyError, match="archive_too_large"):
            inspect_archive(
                archive,
                limits=_limits(max_central_directory_bytes=10),
                file_types=FILE_TYPES,
                image_suffixes=IMAGES,
            )

    def test_refuses_a_path_longer_than_the_byte_budget(self, tmp_path: Path) -> None:
        archive = _archive(tmp_path / "long.zip", {("a" * 300) + ".stl": b"x"})

        # Bytes, not characters: a multi-byte name can be far longer on disk than
        # it looks, which is how a path limit gets bypassed.
        with pytest.raises(ArchivePolicyError, match="archive_path_too_deep"):
            inspect_archive(
                archive,
                limits=_limits(max_path_bytes=64),
                file_types=FILE_TYPES,
                image_suffixes=IMAGES,
            )

    def test_refuses_a_path_nested_deeper_than_the_limit(self, tmp_path: Path) -> None:
        archive = _archive(tmp_path / "deep.zip", {"a/b/c/part.stl": b"x"})

        with pytest.raises(ArchivePolicyError, match="archive_path_too_deep"):
            inspect_archive(
                archive,
                limits=_limits(max_depth=2),
                file_types=FILE_TYPES,
                image_suffixes=IMAGES,
            )

    def test_skips_directory_entries_without_counting_them(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "dirs.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("nested/", b"")
            archive.writestr("nested/part.stl", b"x")

        entries = inspect_archive(
            path,
            limits=_limits(),
            file_types=FILE_TYPES,
            image_suffixes=IMAGES,
        )

        # A directory entry carries no bytes and must not consume the entry
        # budget, or a deeply-foldered archive fails for the wrong reason.
        assert [entry.name for entry in entries] == ["nested/part.stl"]

    def test_refuses_a_single_entry_over_the_entry_budget(self, tmp_path: Path) -> None:
        archive = _archive(tmp_path / "big.zip", {"part.stl": b"x" * 200})

        with pytest.raises(ArchivePolicyError, match="archive_entry_too_large"):
            inspect_archive(
                archive,
                limits=_limits(max_entry_bytes=100),
                file_types=FILE_TYPES,
                image_suffixes=IMAGES,
            )


class TestExtractSelectedFailures:
    def test_removes_everything_it_staged_when_one_entry_is_refused(
        self, tmp_path: Path
    ) -> None:
        archive = _archive(
            tmp_path / "mixed.zip",
            {"good.stl": b"x", "huge.stl": b"x" * 500},
        )
        staging = tmp_path / "staging"
        staging.mkdir()

        with pytest.raises(ArchivePolicyError, match="archive_entry_too_large"):
            extract_selected(
                archive,
                ["good.stl", "huge.stl"],
                staging_dir=staging,
                max_entry_bytes=100,
                importable_suffixes={".stl"},
            )

        # All-or-nothing: a half-extracted archive leaves staged bytes that no
        # row owns, and nothing will ever clean them up.
        assert list(staging.iterdir()) == []

    def test_refuses_an_unsafe_entry_that_was_explicitly_selected(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "evil.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("../escape.stl", b"x")
        staging = tmp_path / "staging"
        staging.mkdir()

        # `inspect_archive` would have refused this archive already; the check is
        # repeated here because the name list arrives from the client, and a
        # caller could name an entry the inspection never returned.
        with pytest.raises(ArchivePolicyError, match="archive_unsafe_entry"):
            extract_selected(
                path,
                ["../escape.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
            )

        assert list(staging.iterdir()) == []

    def test_skips_a_selected_entry_whose_type_is_not_importable(
        self, tmp_path: Path
    ) -> None:
        archive = _archive(
            tmp_path / "readme.zip",
            {"part.stl": b"x", "notes.txt": b"hello", "lid.stl": b"y"},
        )
        staging = tmp_path / "staging"
        staging.mkdir()

        extracted = extract_selected(
            archive,
            ["part.stl", "notes.txt", "lid.stl"],
            staging_dir=staging,
            max_entry_bytes=1024,
            importable_suffixes={".stl"},
        )

        # Selecting a README is not an error — it is simply not imported.
        assert [name for _staged, name in extracted] == ["part.stl", "lid.stl"]

    def test_stages_an_entry_exactly_at_the_limit(self, tmp_path: Path) -> None:
        archive = _archive(tmp_path / "edge.zip", {"part.stl": b"data"})
        staging = tmp_path / "staging"

        extracted = extract_selected(
            archive,
            ["part.stl"],
            staging_dir=staging,
            max_entry_bytes=4,
            importable_suffixes={".stl"},
        )

        assert [path.read_bytes() for path, _name in extracted] == [b"data"]

    def test_names_each_staged_file_uniquely_by_default(self, tmp_path: Path) -> None:
        archive = _archive(
            tmp_path / "two.zip", {"a/part.stl": b"x", "b/part.stl": b"y"}
        )
        staging = tmp_path / "staging"
        staging.mkdir()

        extracted = extract_selected(
            archive,
            ["a/part.stl", "b/part.stl"],
            staging_dir=staging,
            max_entry_bytes=1024,
            importable_suffixes={".stl"},
        )

        # Two entries can share a basename in different folders; staging them
        # under that name would have the second overwrite the first.
        staged = [path.name for path, _name in extracted]
        assert len(set(staged)) == 2
        assert all(name.endswith(".stl") for name in staged)


class TestExtractionCancellation:
    def test_removes_completed_entries_after_boundary_cancellation(self, tmp_path):
        archive = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        original = archive.read_bytes()
        staging = tmp_path / "staging"
        names = iter(("first.stl", "second.stl"))
        cancellation = KeyboardInterrupt("cancelled entry")
        entries = 0

        def checkpoint():
            nonlocal entries
            entries += 1
            if entries == 2:
                assert (staging / "first.stl").read_bytes() == b"first"
                raise cancellation

        with pytest.raises(KeyboardInterrupt) as raised:
            extract_selected(
                archive,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
                name_factory=lambda _suffix: next(names),
                on_entry=checkpoint,
            )

        assert raised.value is cancellation
        assert list(staging.iterdir()) == []
        assert archive.read_bytes() == original

    def test_cancels_an_archive_entry_between_blocks(self, tmp_path):
        archive = _archive(
            tmp_path / "bundle.zip", {"large.stl": b"x" * (1024 * 1024 + 1)}
        )
        original = archive.read_bytes()
        staging = tmp_path / "staging"
        cancellation = KeyboardInterrupt("cancelled block")
        chunks = 0

        def checkpoint():
            nonlocal chunks
            chunks += 1
            if chunks == 2:
                raise cancellation

        with pytest.raises(KeyboardInterrupt) as raised:
            extract_selected(
                archive,
                ["large.stl"],
                staging_dir=staging,
                max_entry_bytes=2 * 1024 * 1024,
                importable_suffixes={".stl"},
                on_chunk=checkpoint,
            )

        assert raised.value is cancellation
        assert list(staging.iterdir()) == []
        assert archive.read_bytes() == original

    def test_preserves_a_replacement_during_cancellation_cleanup(self, tmp_path):
        archive = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        original = archive.read_bytes()
        staging = tmp_path / "staging"
        staging.mkdir()
        replacement = staging / "replacement"
        replacement.write_bytes(b"another writer")
        names = iter(("first.stl", "second.stl"))
        cancellation = KeyboardInterrupt("cancelled entry")
        entries = 0

        def checkpoint():
            nonlocal entries
            entries += 1
            if entries == 2:
                replacement.replace(staging / "first.stl")
                raise cancellation

        with pytest.raises(KeyboardInterrupt) as raised:
            extract_selected(
                archive,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
                name_factory=lambda _suffix: next(names),
                on_entry=checkpoint,
            )

        assert raised.value is cancellation
        assert (staging / "first.stl").read_bytes() == b"another writer"
        assert sorted(item.name for item in staging.iterdir()) == ["first.stl"]
        assert archive.read_bytes() == original

    def test_preserves_cancellation_when_cleanup_fails(self, tmp_path, monkeypatch):
        archive = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        original = archive.read_bytes()
        staging = tmp_path / "staging"
        names = iter(("first.stl", "second.stl"))
        cancellation = KeyboardInterrupt("cancelled entry")
        entries = 0
        unlink = Path.unlink

        def fail_owned_cleanup(path, *args, **kwargs):
            if path == staging / "first.stl":
                raise PermissionError("cleanup refused")
            return unlink(path, *args, **kwargs)

        def checkpoint():
            nonlocal entries
            entries += 1
            if entries == 2:
                raise cancellation

        monkeypatch.setattr(Path, "unlink", fail_owned_cleanup)

        with pytest.raises(KeyboardInterrupt) as raised:
            extract_selected(
                archive,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
                name_factory=lambda _suffix: next(names),
                on_entry=checkpoint,
            )

        assert raised.value is cancellation
        assert (staging / "first.stl").read_bytes() == b"first"
        assert archive.read_bytes() == original

    def test_tolerates_a_staged_file_already_gone_during_cleanup(self, tmp_path):
        archive = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        staging = tmp_path / "staging"
        names = iter(("first.stl", "second.stl"))
        cancellation = KeyboardInterrupt("cancelled entry")
        entries = 0

        def checkpoint():
            nonlocal entries
            entries += 1
            if entries == 2:
                (staging / "first.stl").unlink()
                raise cancellation

        with pytest.raises(KeyboardInterrupt) as raised:
            extract_selected(
                archive,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
                name_factory=lambda _suffix: next(names),
                on_entry=checkpoint,
            )

        assert raised.value is cancellation
        # A file someone else already removed is not a cleanup failure.
        assert getattr(raised.value, "__notes__", []) == []
        assert list(staging.iterdir()) == []

    def test_preserves_a_collided_destination(self, tmp_path):
        archive = _archive(
            tmp_path / "bundle.zip", {"a.stl": b"first", "b.stl": b"second"}
        )
        original = archive.read_bytes()
        staging = tmp_path / "staging"
        staging.mkdir()
        (staging / "second.stl").write_bytes(b"already owned")
        names = iter(("first.stl", "second.stl"))

        with pytest.raises(FileExistsError):
            extract_selected(
                archive,
                ["a.stl", "b.stl"],
                staging_dir=staging,
                max_entry_bytes=1024,
                importable_suffixes={".stl"},
                name_factory=lambda _suffix: next(names),
            )

        assert (staging / "second.stl").read_bytes() == b"already owned"
        assert sorted(item.name for item in staging.iterdir()) == ["second.stl"]
        assert archive.read_bytes() == original
