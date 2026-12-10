"""TAR, 7z, RAR and inner ZIP archives become the stored ZIP the review flow reads.

The review lists entry ids from that ZIP and the later selection rewrites the
archive again, so the output must be byte-identical every time. The rewrite is
also the only place these formats meet the archive limits: every refusal the
ZIP inspector makes for a ZIP has to be made here for the other formats.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from printstash_core.files.archives import ArchiveLimits, ArchivePolicyError

from app.modules.ingestion import archive_formats
from app.modules.ingestion.archive_formats import ArchiveFormat
from tests.factories.content import (
    encrypted_zip_bytes,
    rar_bytes,
    seven_zip_bytes,
    tar_bytes,
    zip_bytes,
)

LIMITS = ArchiveLimits(
    max_entries=10,
    max_entry_bytes=1000,
    max_total_bytes=1500,
    max_central_directory_bytes=1 << 20,
    max_path_bytes=64,
    max_depth=3,
)
ENTRIES = {"pack/a.stl": b"solid a", "pack/deep/b.3mf": b"PK-3mf", "notes.txt": b"n"}


def _keep(name: str) -> bool:
    return not name.endswith(".txt")


def _build(archive: ArchiveFormat, entries: dict[str, bytes]) -> bytes:
    if archive is ArchiveFormat.TAR:
        return tar_bytes(entries)
    if archive is ArchiveFormat.SEVEN_ZIP:
        return seven_zip_bytes(entries)
    if archive is ArchiveFormat.ZIP:
        return zip_bytes(entries)
    return rar_bytes(entries)


def _transcode(tmp_path: Path, archive: ArchiveFormat, data: bytes, name="out.zip"):
    source = tmp_path / f"source.{archive.value}"
    source.write_bytes(data)
    target = tmp_path / name
    archive_formats.transcode_to_zip(
        source, archive, target, limits=LIMITS, keep=_keep, on_chunk=lambda: None
    )
    return target


FORMATS = [
    ArchiveFormat.TAR,
    ArchiveFormat.SEVEN_ZIP,
    ArchiveFormat.RAR,
    ArchiveFormat.ZIP,
]


class TestFormatNames:
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            ("pack.zip", ArchiveFormat.ZIP),
            ("Pack.TAR.GZ", ArchiveFormat.TAR),
            ("pack.tgz", ArchiveFormat.TAR),
            ("pack.tar.xz", ArchiveFormat.TAR),
            ("pack.tar.bz2", ArchiveFormat.TAR),
            ("pack.tar", ArchiveFormat.TAR),
            ("pack.7z", ArchiveFormat.SEVEN_ZIP),
            ("pack.rar", ArchiveFormat.RAR),
            ("part.stl", None),
            ("part.stl.gz", None),
        ],
    )
    def test_names_the_archive_its_suffix_names(self, filename, expected) -> None:
        assert archive_formats.named_format(filename) is expected

    def test_keeps_the_whole_compound_suffix(self) -> None:
        assert archive_formats.archive_suffix("pack.tar.gz") == ".tar.gz"


class TestSniffing:
    @pytest.mark.parametrize(
        ("data", "expected"),
        [
            (zip_bytes({"a.stl": b"x"}), ArchiveFormat.ZIP),
            (tar_bytes({"a.stl": b"x"}), ArchiveFormat.TAR),
            (tar_bytes({"a.stl": b"x"}, compression=""), ArchiveFormat.TAR),
            (seven_zip_bytes({"a.stl": b"x"}), ArchiveFormat.SEVEN_ZIP),
            (rar_bytes({"a.stl": b"x"}), ArchiveFormat.RAR),
            (b"solid part\nendsolid\n", None),
        ],
        ids=["zip", "tar.gz", "tar", "7z", "rar", "stl"],
    )
    def test_recognizes_an_archive_by_its_bytes(self, tmp_path, data, expected) -> None:
        path = tmp_path / "download"
        path.write_bytes(data)

        assert archive_formats.sniff_format(path) is expected


@pytest.mark.parametrize("archive", FORMATS, ids=lambda archive: archive.value)
class TestTranscoding:
    def test_keeps_models_with_their_paths(self, tmp_path, archive) -> None:
        target = _transcode(tmp_path, archive, _build(archive, ENTRIES))

        with zipfile.ZipFile(target) as output:
            assert {info.filename: output.read(info) for info in output.infolist()} == {
                "pack/a.stl": b"solid a",
                "pack/deep/b.3mf": b"PK-3mf",
            }

    def test_stores_members_uncompressed(self, tmp_path, archive) -> None:
        target = _transcode(tmp_path, archive, _build(archive, ENTRIES))

        with zipfile.ZipFile(target) as output:
            assert {info.compress_type for info in output.infolist()} == {
                zipfile.ZIP_STORED
            }

    def test_writes_identical_bytes_on_every_run(self, tmp_path, archive) -> None:
        data = _build(archive, ENTRIES)
        first = _transcode(tmp_path, archive, data, "first.zip")
        second = _transcode(tmp_path, archive, data, "second.zip")

        assert (
            hashlib.sha256(first.read_bytes()).digest()
            == hashlib.sha256(second.read_bytes()).digest()
        )

    def test_plans_at_least_the_bytes_it_writes(self, tmp_path, archive) -> None:
        source = tmp_path / "source"
        source.write_bytes(_build(archive, ENTRIES))
        planned = archive_formats.planned_zip_bytes(
            source, archive, limits=LIMITS, keep=_keep, on_chunk=lambda: None
        )

        target = _transcode(tmp_path, archive, source.read_bytes())

        assert target.stat().st_size <= planned

    def test_refuses_an_entry_over_the_entry_limit(self, tmp_path, archive) -> None:
        data = _build(archive, {"big.stl": b"x" * 1001})

        with pytest.raises(ArchivePolicyError, match="archive_entry_too_large"):
            _transcode(tmp_path, archive, data)

    def test_refuses_kept_bytes_over_the_total_limit(self, tmp_path, archive) -> None:
        data = _build(archive, {"a.stl": b"x" * 800, "b.stl": b"y" * 800})

        with pytest.raises(ArchivePolicyError, match="archive_too_large"):
            _transcode(tmp_path, archive, data)

    def test_refuses_more_entries_than_the_limit(self, tmp_path, archive) -> None:
        data = _build(archive, {f"{index}.txt": b"" for index in range(11)})

        with pytest.raises(ArchivePolicyError, match="archive_too_many_entries"):
            _transcode(tmp_path, archive, data)

    def test_refuses_a_path_deeper_than_the_limit(self, tmp_path, archive) -> None:
        data = _build(archive, {"a/b/c/d/e.stl": b"x"})

        with pytest.raises(ArchivePolicyError, match="archive_path_too_deep"):
            _transcode(tmp_path, archive, data)

    def test_refuses_names_equal_after_case_folding(self, tmp_path, archive) -> None:
        data = _build(archive, {"Part.stl": b"x", "part.STL": b"y"})

        with pytest.raises(ArchivePolicyError, match="archive_duplicate_entry"):
            _transcode(tmp_path, archive, data)


class TestTranscodingPaths:
    # py7zr refuses to write a traversing name, so no 7z fixture can hold one.
    @pytest.mark.parametrize(
        "archive",
        [ArchiveFormat.TAR, ArchiveFormat.RAR],
        ids=lambda archive: archive.value,
    )
    def test_refuses_a_traversing_path(self, tmp_path, archive) -> None:
        data = _build(archive, {"../escape.stl": b"x"})

        with pytest.raises(ArchivePolicyError, match="archive_unsafe_entry"):
            _transcode(tmp_path, archive, data)


class TestTarMembers:
    def test_drops_symbolic_links(self, tmp_path) -> None:
        data = tar_bytes({"a.stl": b"x"}, links={"escape.stl": "/etc/passwd"})

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["a.stl"]

    def test_refuses_a_truncated_archive(self, tmp_path) -> None:
        data = tar_bytes({"a.stl": b"x" * 600}, compression="")[:700]

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _transcode(tmp_path, ArchiveFormat.TAR, data)


def _hostile_tar(member_type: bytes, declared: int) -> bytes:
    """A bz2 TAR whose first member declares *declared* zero bytes of *member_type*.

    The shape of the audit's probes: a few hundred bytes on disk that
    ``tarfile`` would inflate in full while parsing it.
    """
    import bz2
    import tarfile

    info = tarfile.TarInfo("x")
    info.size = declared
    info.type = member_type
    compressor = bz2.BZ2Compressor(9)
    parts = [compressor.compress(info.tobuf(format=tarfile.GNU_FORMAT))]
    block = bytes(1 << 20)
    remaining = declared + (-declared % 512)
    while remaining:
        parts.append(compressor.compress(block[: min(remaining, len(block))]))
        remaining -= min(remaining, len(block))
    body = b"solid a"
    tail = tarfile.TarInfo("a.stl")
    tail.size = len(body)
    parts.append(compressor.compress(tail.tobuf(format=tarfile.GNU_FORMAT)))
    parts.append(compressor.compress(body + bytes(-len(body) % 512) + bytes(1024)))
    parts.append(compressor.flush())
    return b"".join(parts)


def _plan(tmp_path: Path, data: bytes, limits: ArchiveLimits = LIMITS, on_chunk=None):
    source = tmp_path / "source.tar"
    source.write_bytes(data)
    return archive_formats.planned_zip_bytes(
        source,
        ArchiveFormat.TAR,
        limits=limits,
        keep=_keep,
        on_chunk=on_chunk or (lambda: None),
    )


WIDE = ArchiveLimits(
    max_entries=10,
    max_entry_bytes=1000,
    max_total_bytes=1500,
    max_central_directory_bytes=1 << 20,
    max_path_bytes=1024,
    max_depth=32,
)


class TestHostileTarHeaders:
    """A tiny TAR must not drive memory or CPU before any limit applies (F1)."""

    def test_refuses_a_long_name_payload_over_the_path_limit(self, tmp_path) -> None:
        import tarfile
        import time

        data = _hostile_tar(tarfile.GNUTYPE_LONGNAME, 16 << 20)
        started = time.process_time()

        with pytest.raises(ArchivePolicyError, match="archive_path_too_deep"):
            _plan(tmp_path, data)

        assert time.process_time() - started < 0.5

    def test_refuses_an_unknown_member_type_without_inflating_it(
        self, tmp_path
    ) -> None:
        import time

        data = _hostile_tar(b"Z", 16 << 20)
        started = time.process_time()

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, data)

        assert time.process_time() - started < 0.5

    def test_sniffs_a_hostile_archive_from_its_first_block(self, tmp_path) -> None:
        import tarfile
        import time

        source = tmp_path / "download"
        source.write_bytes(_hostile_tar(tarfile.GNUTYPE_LONGNAME, 16 << 20))
        started = time.process_time()

        assert archive_formats.sniff_format(source) is ArchiveFormat.TAR
        assert time.process_time() - started < 0.1

    def test_counts_every_member_that_is_not_a_file_toward_the_entry_limit(
        self, tmp_path
    ) -> None:
        links = {f"link{i}.stl": "a.stl" for i in range(LIMITS.max_entries)}
        data = tar_bytes({"a.stl": b"x"}, links=links)

        with pytest.raises(ArchivePolicyError, match="archive_too_many_entries"):
            _plan(tmp_path, data)

    def test_refuses_a_stream_that_inflates_past_the_archive_limit(
        self, tmp_path
    ) -> None:
        limits = ArchiveLimits(
            max_entries=3,
            max_entry_bytes=100_000,
            max_total_bytes=100_000,
            max_central_directory_bytes=1 << 20,
            max_path_bytes=64,
            max_depth=3,
        )
        # Neither file is kept, so only the stream budget can refuse them.
        data = tar_bytes({"a.bin": bytes(100_000), "b.bin": bytes(100_000)})

        with pytest.raises(ArchivePolicyError, match="archive_too_large"):
            _plan(tmp_path, data, limits)

    def test_planning_stops_when_the_job_is_cancelled(self, tmp_path) -> None:
        class Cancelled(Exception):
            pass

        def cancelled() -> None:
            raise Cancelled

        with pytest.raises(Cancelled):
            _plan(tmp_path, tar_bytes(ENTRIES), on_chunk=cancelled)

    def test_refuses_a_header_with_a_wrong_checksum(self, tmp_path) -> None:
        data = bytearray(tar_bytes({"a.stl": b"x"}, compression=""))
        data[0] ^= 0x01

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _transcode(tmp_path, ArchiveFormat.TAR, bytes(data))

    @pytest.mark.parametrize("tar_format", ["gnu", "pax", "ustar"])
    def test_keeps_long_paths_in_every_tar_format(self, tmp_path, tar_format) -> None:
        import io
        import tarfile

        name = "/".join(["folder"] * 15) + "/model.stl"  # 116 bytes
        formats = {
            "gnu": tarfile.GNU_FORMAT,
            "pax": tarfile.PAX_FORMAT,
            "ustar": tarfile.USTAR_FORMAT,
        }
        buffer = io.BytesIO()
        with tarfile.open(
            fileobj=buffer, mode="w:xz", format=formats[tar_format]
        ) as archive:
            info = tarfile.TarInfo(name)
            info.size = 5
            archive.addfile(info, io.BytesIO(b"solid"))
            folder = tarfile.TarInfo("folder")
            folder.type = tarfile.DIRTYPE
            archive.addfile(folder)
        source = tmp_path / "source.tar.xz"
        source.write_bytes(buffer.getvalue())
        target = tmp_path / "out.zip"

        archive_formats.transcode_to_zip(
            source,
            ArchiveFormat.TAR,
            target,
            limits=WIDE,
            keep=_keep,
            on_chunk=lambda: None,
        )

        with zipfile.ZipFile(target) as output:
            assert {n: output.read(n) for n in output.namelist()} == {name: b"solid"}


def _block(
    name: bytes = b"a.stl",
    *,
    size: bytes | None = None,
    kind: bytes = b"0",
    length: int = 0,
    prefix: bytes = b"",
) -> bytes:
    """One hand-built ustar header block with a correct checksum."""
    block = bytearray(512)
    block[0 : len(name)] = name
    block[100:108] = b"0000644\0"
    block[124:136] = size if size is not None else b"%011o\0" % length
    block[156:157] = kind
    block[257:265] = b"ustar\x0000"
    block[345 : 345 + len(prefix)] = prefix
    block[148:156] = b" " * 8
    block[148:156] = b"%06o\0 " % sum(block)
    return bytes(block)


def _member(header: bytes, payload: bytes = b"") -> bytes:
    return header + payload + bytes(-len(payload) % 512)


def _raw_tar(*members: bytes) -> bytes:
    return b"".join(members) + bytes(1024)


def _pax(records: bytes, *, kind: bytes = b"x") -> bytes:
    return _member(_block(b"pax", kind=kind, length=len(records)), records)


def _record(key: str, value: str) -> bytes:
    body = f" {key}={value}\n".encode()
    length = len(body) + len(str(len(body)))
    length = len(body) + len(str(length))
    return str(length).encode() + body


class TestTarHeaderFields:
    """Hand-built headers reach every refusal of the TAR reader."""

    def test_reads_a_size_in_base_256(self, tmp_path) -> None:
        size = b"\x80" + bytes(10) + b"\x05"
        data = _raw_tar(_member(_block(size=size), b"solid"))

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.read("a.stl") == b"solid"

    def test_joins_the_ustar_prefix_to_the_name(self, tmp_path) -> None:
        data = _raw_tar(_member(_block(b"a.stl", prefix=b"pack", length=1), b"x"))

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["pack/a.stl"]

    @pytest.mark.parametrize(
        "header",
        [
            _block(size=b"\xff" + bytes(11)),
            _block(size=b"not-octal\0\0\0"),
            _block(b"\xff\xfe.stl", length=1),
            _block(kind=b"S", length=1),
        ],
        ids=["negative-base-256", "non-octal", "non-utf8-name", "gnu-sparse"],
    )
    def test_refuses_an_unreadable_header_field(self, tmp_path, header) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, _raw_tar(_member(header, b"x")))

    def test_reads_an_empty_size_as_zero(self, tmp_path) -> None:
        data = _raw_tar(_block(b"empty/", size=bytes(12), kind=b"5"))

        assert _plan(tmp_path, data) > 0

    def test_refuses_a_partial_header_block(self, tmp_path) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, _block(length=1)[:300])

    def test_refuses_a_payload_cut_short(self, tmp_path) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, _block(length=900) + b"x" * 100)

    def test_refuses_a_damaged_compressed_stream(self, tmp_path) -> None:
        data = tar_bytes({"a.stl": b"solid" * 400}, compression="gz")

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, data[: len(data) // 2] + b"garbage" * 40)

    def test_takes_the_member_path_from_a_pax_header(self, tmp_path) -> None:
        data = _raw_tar(
            _pax(_record("path", "pack/named.stl")),
            _member(_block(b"short", length=1), b"x"),
        )

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["pack/named.stl"]

    def test_takes_the_member_size_from_a_pax_header(self, tmp_path) -> None:
        data = _raw_tar(
            _pax(_record("size", "5")),
            _member(_block(size=b"\0" * 12), b"solid"),
        )

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.read("a.stl") == b"solid"

    def test_ignores_a_global_pax_header(self, tmp_path) -> None:
        data = _raw_tar(
            _pax(_record("path", "ignored.stl"), kind=b"g"),
            _member(_block(length=1), b"x"),
        )

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["a.stl"]

    @pytest.mark.parametrize(
        "records",
        [
            b"no-space-here",
            b"x1 path=a\n",
            b"3 path=a.stl\n",
            b"12 path=a.stl",
            b"8 pathab\n",
            _record("path", "a").replace(b"a\n", b"\xff\n"),
            _record("GNU.sparse.map", "0,0"),
            _record("size", "five"),
        ],
        ids=[
            "no-length",
            "non-numeric-length",
            "length-too-short",
            "no-newline",
            "no-equals",
            "non-utf8-value",
            "sparse",
            "non-numeric-size",
        ],
    )
    def test_refuses_a_malformed_pax_header(self, tmp_path, records) -> None:
        data = _raw_tar(_pax(records), _member(_block(length=1), b"x"))

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, data)

    def test_refuses_an_oversized_pax_header(self, tmp_path) -> None:
        records = _record("comment", "x" * (64 * 1024))

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _plan(tmp_path, _raw_tar(_pax(records)))

    def test_refuses_a_long_link_target_over_the_path_limit(self, tmp_path) -> None:
        header = _block(b"././@LongLink", kind=b"K", length=LIMITS.max_path_bytes + 2)

        with pytest.raises(ArchivePolicyError, match="archive_path_too_deep"):
            _plan(tmp_path, _raw_tar(_member(header, b"x" * 66)))

    def test_skips_a_long_link_target_within_the_path_limit(self, tmp_path) -> None:
        data = _raw_tar(
            _member(_block(b"././@LongLink", kind=b"K", length=7), b"target\0"),
            _block(b"link.stl", kind=b"1"),
            _member(_block(length=1), b"x"),
        )

        target = _transcode(tmp_path, ArchiveFormat.TAR, data)

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["a.stl"]


class TestTarSniffing:
    @pytest.mark.parametrize(
        "data",
        [
            b"\x1f\x8bnot really gzip at all",
            bytes(512),
            b"too short to hold a header",
            _block()[:148] + b"999999\0 " + _block()[156:],
        ],
        ids=["damaged-gzip", "zero-block", "short", "bad-checksum"],
    )
    def test_names_no_format_for_bytes_without_a_tar_header(
        self, tmp_path, data
    ) -> None:
        source = tmp_path / "download"
        source.write_bytes(data)

        assert archive_formats.sniff_format(source) is None


class TestSevenZipMembers:
    def test_refuses_an_encrypted_archive(self, tmp_path) -> None:
        data = seven_zip_bytes({"a.stl": b"x"}, password="secret")

        with pytest.raises(ArchivePolicyError, match="archive_encrypted"):
            _transcode(tmp_path, ArchiveFormat.SEVEN_ZIP, data)

    def test_refuses_bytes_that_are_not_a_7z(self, tmp_path) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _transcode(tmp_path, ArchiveFormat.SEVEN_ZIP, b"7z\xbc\xaf\x27\x1cbroken")

    def test_transcodes_an_archive_with_several_folders(self, tmp_path) -> None:
        # Non-solid 7z holds one folder per file; py7zr extracts folders on
        # threads when given a path, which opened two ZIP write handles at once.
        import py7zr

        entries = {f"part{i}.stl": bytes([i]) * 200 for i in range(4)}
        target = tmp_path / "split.7z"
        # Each append session writes its own folder.
        for index, (name, body) in enumerate(entries.items()):
            with py7zr.SevenZipFile(target, mode="a" if index else "w") as archive:
                archive.writestr(body, name)
        with py7zr.SevenZipFile(target, mode="r") as archive:
            streams = archive.header.main_streams
            assert streams is not None and streams.unpackinfo is not None
            assert streams.unpackinfo.numfolders > 1

        out = _transcode(tmp_path, ArchiveFormat.SEVEN_ZIP, target.read_bytes())

        with zipfile.ZipFile(out) as result:
            assert {name: result.read(name) for name in result.namelist()} == entries


class TestZipMembers:
    def test_refuses_an_encrypted_member(self, tmp_path) -> None:
        data = encrypted_zip_bytes({"a.stl": b"solid"})

        with pytest.raises(ArchivePolicyError, match="archive_encrypted"):
            _transcode(tmp_path, ArchiveFormat.ZIP, data)

    def test_drops_a_symbolic_link(self, tmp_path) -> None:
        import io
        import stat

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.stl", b"solid")
            link = zipfile.ZipInfo("secret.stl")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "/etc/passwd")

        target = _transcode(tmp_path, ArchiveFormat.ZIP, buffer.getvalue())

        with zipfile.ZipFile(target) as output:
            assert output.namelist() == ["a.stl"]

    def test_refuses_a_member_that_fails_its_checksum(self, tmp_path) -> None:
        data = bytearray(zip_bytes({"a.stl": b"solid original"}, compress=False))
        data[data.find(b"original")] = ord("O")

        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _transcode(tmp_path, ArchiveFormat.ZIP, bytes(data))

    def test_refuses_a_central_directory_over_its_limit(self, tmp_path) -> None:
        source = tmp_path / "source.zip"
        source.write_bytes(zip_bytes({f"{index}.stl": b"s" for index in range(5)}))
        limits = ArchiveLimits(
            max_entries=10,
            max_entry_bytes=1000,
            max_total_bytes=1500,
            max_central_directory_bytes=64,
            max_path_bytes=64,
            max_depth=3,
        )

        with pytest.raises(ArchivePolicyError, match="archive_too_large"):
            archive_formats.plan_zip(
                source,
                ArchiveFormat.ZIP,
                limits=limits,
                keep=lambda _name: True,
                on_chunk=lambda: None,
            )


class TestPlanZip:
    @pytest.mark.parametrize("archive", FORMATS, ids=lambda archive: archive.value)
    def test_plans_the_kept_files_with_their_inflated_bytes(
        self, tmp_path, archive
    ) -> None:
        source = tmp_path / "source"
        source.write_bytes(_build(archive, ENTRIES))

        plan = archive_formats.plan_zip(
            source, archive, limits=LIMITS, keep=_keep, on_chunk=lambda: None
        )

        assert (plan.files, plan.inflated_bytes) == (
            2,
            len(b"solid a") + len(b"PK-3mf"),
        )


class TestRarMembers:
    def test_refuses_bytes_that_are_not_a_rar(self, tmp_path) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_invalid"):
            _transcode(tmp_path, ArchiveFormat.RAR, b"Rar!\x1a\x07\x00broken")


class _Sink:
    def __init__(self, name: str, store: dict[str, bytes]) -> None:
        self.name, self.store, self.chunks = name, store, []

    def write(self, chunk: bytes, /) -> int:
        self.chunks.append(chunk)
        return len(chunk)

    def close(self) -> None:
        self.store[self.name] = b"".join(self.chunks)


def _read(
    tmp_path: Path, archive: ArchiveFormat, data: bytes, *, on_encrypted=None
) -> tuple[dict[str, bytes], archive_formats.MemberCounts]:
    source = tmp_path / "source"
    source.write_bytes(data)
    store: dict[str, bytes] = {}

    from contextlib import contextmanager

    @contextmanager
    def open_target(name: str, size: int):
        sink = _Sink(name, store)
        yield sink
        sink.close()

    counts = archive_formats.read_members(
        source,
        archive,
        limits=LIMITS,
        keep=lambda name, _size: _keep(name),
        open_target=open_target,
        on_chunk=lambda: None,
        on_encrypted=on_encrypted,
    )
    return store, counts


class TestReadMembers:
    """The in-place read a Library source indexes archived models from (#696)."""

    @pytest.mark.parametrize("archive", FORMATS, ids=lambda archive: archive.value)
    def test_streams_each_kept_member_into_its_own_target(
        self, tmp_path, archive
    ) -> None:
        store, counts = _read(tmp_path, archive, _build(archive, ENTRIES))

        assert store == {"pack/a.stl": b"solid a", "pack/deep/b.3mf": b"PK-3mf"}
        assert (counts.files, counts.inflated_bytes) == (2, 13)

    @pytest.mark.parametrize("archive", FORMATS, ids=lambda archive: archive.value)
    def test_counts_without_writing_anything(self, tmp_path, archive) -> None:
        source = tmp_path / "source"
        source.write_bytes(_build(archive, ENTRIES))

        counts = archive_formats.count_members(
            source,
            archive,
            limits=LIMITS,
            keep=lambda name, _size: _keep(name),
            on_chunk=lambda: None,
        )

        assert (counts.files, counts.inflated_bytes) == (2, 13)

    def test_passes_over_an_encrypted_entry_it_is_told_about(self, tmp_path) -> None:
        told: list[str] = []

        store, _counts = _read(
            tmp_path,
            ArchiveFormat.ZIP,
            encrypted_zip_bytes({"secret.stl": b"solid s"}),
            on_encrypted=lambda name, _size: told.append(name),
        )

        assert store == {}
        assert told == ["secret.stl"]

    def test_an_encrypted_entry_refuses_the_archive_without_a_handler(
        self, tmp_path
    ) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_encrypted"):
            _read(
                tmp_path,
                ArchiveFormat.ZIP,
                encrypted_zip_bytes({"secret.stl": b"solid s"}),
            )

    def test_counting_can_skip_encrypted_entries(self, tmp_path) -> None:
        source = tmp_path / "source"
        source.write_bytes(encrypted_zip_bytes({"secret.stl": b"solid s"}))

        counts = archive_formats.count_members(
            source,
            ArchiveFormat.ZIP,
            limits=LIMITS,
            keep=lambda name, _size: True,
            on_chunk=lambda: None,
            skip_encrypted=True,
        )

        assert counts.files == 0

    def test_a_whole_encrypted_7z_is_refused_even_with_a_handler(
        self, tmp_path
    ) -> None:
        with pytest.raises(ArchivePolicyError, match="archive_encrypted"):
            _read(
                tmp_path,
                ArchiveFormat.SEVEN_ZIP,
                seven_zip_bytes({"a.stl": b"solid a"}, password="pw"),
                on_encrypted=lambda _name, _size: None,
            )

    def test_the_limits_refuse_an_archive_read_in_place(self, tmp_path) -> None:
        many = {f"{i}.stl": b"solid" for i in range(LIMITS.max_entries + 1)}

        with pytest.raises(ArchivePolicyError):
            _read(tmp_path, ArchiveFormat.ZIP, zip_bytes(many))
