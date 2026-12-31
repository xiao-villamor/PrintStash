"""Structural reads must not lose markup on either side of a mesh window."""

import io
import os
import sys
import zipfile
from types import ModuleType

import pytest

from app.modules.media import (
    three_mf_bounds,
    three_mf_native,
    three_mf_plates,
)
from app.modules.media import (
    three_mf_package as package,
)
from app.modules.media.mesh_telemetry import NativeFallback
from app.modules.media.native_entry import NativeEntry
from tests.factories.content import zip_bytes
from tests.factories.geometry import three_mf
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)

PART = "3D/3dmodel.model"


@pytest.fixture
def native_windows(with_native_extension, monkeypatch):
    entry = NativeEntry("MeshWindows", "MESH_WINDOW_ABI", 4)
    monkeypatch.setattr(package, "_MESH_WINDOW", entry)
    assert entry.available()
    monkeypatch.setattr(package, "_CHUNK_BYTES", 64)
    monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", 64)


class TestMarkupWindows:
    @pytest.mark.parametrize("old", [False, True])
    def test_preserves_raw_markup_without_a_compatible_module(self, monkeypatch, old):
        module = ModuleType("printstash_native") if old else None
        if module is not None:
            monkeypatch.setattr(module, "MESH_WINDOW_ABI", 2, raising=False)
        monkeypatch.setitem(sys.modules, "printstash_native", module)
        entry = NativeEntry("MeshWindows", "MESH_WINDOW_ABI", 4)
        monkeypatch.setattr(package, "_MESH_WINDOW", entry)
        data = b'<vertex x="0"/><triangle v1="1"/><vertex x="1"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            actual = b"".join(package.markup_windows(archive, archive.getinfo(PART)))

        assert actual == data


class TestDirectoryDigest:
    def _digest(self, entries: dict[str, bytes]) -> str:
        with zipfile.ZipFile(io.BytesIO(zip_bytes(entries))) as archive:
            return package.directory_digest(archive)

    @pytest.mark.parametrize("offset", [-1, 2**64])
    def test_rejects_an_invalid_part_offset(self, offset):
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: b"<model/>"}))) as archive:
            archive.getinfo(PART).header_offset = offset

            with pytest.raises(zipfile.BadZipFile):
                package.directory_digest(archive)

    def test_is_the_same_for_the_same_entries(self):
        entries = {PART: b"<model/>", "Metadata/a.txt": b"a"}

        assert self._digest(entries) == self._digest(dict(entries))

    def test_changes_with_a_parts_content_of_the_same_size(self):
        assert self._digest({PART: b"<model a='1'/>"}) != self._digest(
            {PART: b"<model a='2'/>"}
        )

    def test_changes_with_an_entry_name(self):
        assert self._digest({PART: b"<model/>"}) != self._digest(
            {"3D/other.model": b"<model/>"}
        )

    def test_changes_with_an_added_entry(self):
        assert self._digest({PART: b"<model/>"}) != self._digest(
            {PART: b"<model/>", "Metadata/a.txt": b""}
        )


@pytest.mark.usefixtures("native_windows")
class TestNativeWindows:
    @pytest.mark.parametrize("compressed", [False, True])
    @pytest.mark.parametrize("size", [1, 7, 24, 64, 128])
    def test_keeps_markup_lossless_across_compressed_chunks(
        self, compressed, size, monkeypatch
    ):
        data = (
            b'<model><vertex x="triangle"/><triangle v1="1"/>' * 3
            + b'<!ENTITY example "text"><t:object id="1"/><item objectid="1"/>'
            + b'<triangle v2="2"/>' * 5
            + b"</model>"
        )
        with zipfile.ZipFile(
            io.BytesIO(zip_bytes({PART: data}, compress=compressed))
        ) as archive:
            part = archive.getinfo(PART)
            with monkeypatch.context() as portable:
                portable.setattr(package._MESH_WINDOW, "module", lambda: None)
                raw = list(package.windows(archive, part, chunk_bytes=size))
            actual = list(package.windows(archive, part, chunk_bytes=size))

        assert len(actual) == len(raw)
        assert any(isinstance(item, int) for item in actual)
        for expected, item in zip(raw, actual, strict=True):
            assert isinstance(expected, bytes)
            if isinstance(item, int):
                # No unknown tag may be hidden by a mesh-only count.
                assert all(
                    start.startswith((b"vertex ", b"triangle "))
                    for start in expected.split(b"<")[1:]
                )
                assert item == expected.count(b"triangle")
            else:
                assert item == expected
        assert b"<!ENTITY" in b"".join(
            item for item in actual if isinstance(item, bytes)
        )

    def test_drops_only_mesh_runs_in_the_markup_reader(self, monkeypatch):
        monkeypatch.setattr(package, "_CHUNK_BYTES", 1024)
        head = b"<model><resources><object><mesh>"
        tail = (
            b'</mesh></object></resources><build><item objectid="1"/></build></model>'
        )
        data = head + b'<vertex x="triangle"/><triangle v1="1"/>' * 8 + tail
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            part = archive.getinfo(PART)
            assert b"".join(package.markup_windows(archive, part)) == head + tail
            admission = list(package.windows(archive, part))

        # In a mixed window admission still sees the literal occurrences in text.
        assert b"".join(x for x in admission if isinstance(x, bytes)) == data

    def test_preserves_structural_matches_through_every_physical_split(
        self, monkeypatch
    ):
        data = (
            b'<vertex x="<!ENTITY name>"/><triangle v1="1"/><vertex:model/>'
            b'<model unit="inch"><p:item objectid="2"/><triangle:item/>'
            b'<item x="<vertex a=1>"><!DOCTYPE root><item objectid="unfinished'
        )

        def structure(window):
            assert isinstance(window, bytes)
            return (
                package.declares_dtd(window),
                [m.groups() for m in three_mf_native._TAG.finditer(window)],
                [m.groups() for m in three_mf_plates._MODEL.finditer(window)],
                [m.groups() for m in three_mf_plates._ITEM.finditer(window)],
            )

        with zipfile.ZipFile(
            io.BytesIO(zip_bytes({PART: data}, compress=False))
        ) as archive:
            part = archive.getinfo(PART)
            for size in range(1, len(data) + 1):
                with monkeypatch.context() as portable:
                    portable.setattr(package._MESH_WINDOW, "module", lambda: None)
                    raw = list(package.windows(archive, part, chunk_bytes=size))
                compact = package.windows(
                    archive, part, chunk_bytes=size, markup_only=True
                )
                assert list(map(structure, compact)) == list(map(structure, raw)), size

    def test_respects_the_carry_budget_in_the_markup_reader(self, monkeypatch):
        monkeypatch.setattr(package, "_MAX_CARRY_BYTES", 16)
        data = b'<model><vertex x="' + b"0" * 100 + b'"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            part = archive.getinfo(PART)
            windows = package.markup_windows(archive, part)
            assert next(windows) == b"<model>"
            with pytest.raises(package.Ambiguous, match="unterminated tag"):
                next(windows)

    def test_enforces_the_carry_budget_after_the_current_window(self, monkeypatch):
        monkeypatch.setattr(package, "_MAX_CARRY_BYTES", 16)
        data = b'<model><vertex x="' + b"0" * 100 + b'"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            part = archive.getinfo(PART)
            assert list(package.markup_windows(archive, part, whole=False)) == [
                b"<model>"
            ]
            windows = package.windows(archive, part)
            assert next(windows) == b"<model>"
            with pytest.raises(package.Ambiguous, match="unterminated tag"):
                next(windows)

    def test_preserves_the_checkpoint_count_on_mesh_only_windows(self):
        data = b'<triangle v1="1"/>' * 20
        calls = 0

        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise TimeoutError("stop")

        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            windows = package.windows(
                archive, archive.getinfo(PART), checkpoint=checkpoint
            )
            assert isinstance(next(windows), int)
            assert isinstance(next(windows), int)
            with pytest.raises(TimeoutError, match="stop"):
                next(windows)
        assert calls == 3

    def test_refuses_invalid_native_window_sizes(self):
        module = package._MESH_WINDOW.module()
        assert module is not None
        reader = module.MeshWindows()
        for block in (b"", b"x" * (1024 * 1024 + 1)):
            with pytest.raises(ValueError, match="invalid_mesh_window"):
                reader.push(block)
        assert reader.push(b"<" + b"x" * 65535) == (0, 65536)
        assert reader.push(b"x") == (0, 65537)
        with pytest.raises(ValueError, match="invalid_mesh_window"):
            reader.finish()
        with pytest.raises(ValueError, match="invalid_mesh_window"):
            reader.push(b"<")

    def test_bounds_cover_every_placement_across_mesh_runs(self, tmp_path):
        path = tmp_path / "mesh.3mf"
        path.write_bytes(three_mf(build=((1, None), (1, None))))
        result = three_mf_bounds.bounds(
            path,
            face_cap=2_000_000,
            max_model_bytes=1 << 20,
            wall_seconds=60,
            cpu_seconds=60,
        )

        assert result is not None
        # The conservative count includes the opening and closing triangles tags.
        assert result.placed_faces == 2 * (4 + 2)

    @pytest.mark.parametrize("compressed", [False, True], ids=["stored", "deflated"])
    @pytest.mark.parametrize("scan_chunk", [17, 64], ids=lambda c: f"scan-{c}")
    @pytest.mark.parametrize(
        "build",
        [
            pytest.param(((1, None),), id="one-item"),
            pytest.param(
                ((1, None), (1, "1 0 0 0 1 0 0 0 1 20 0 0"), (1, None)), id="placed"
            ),
        ],
    )
    def test_admission_proves_the_answer_the_native_preflight_reads(
        self, tmp_path, monkeypatch, compressed, scan_chunk, build
    ):
        # Admission reads raw windows; the worker reads native markup windows
        # cut at other offsets. Whatever admission carries must be their answer.
        monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", scan_chunk)
        root = three_mf(build=build, unit="inch")
        with zipfile.ZipFile(io.BytesIO(root)) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        entries[PART] = entries[PART].replace(b"<item ", b'<item printable="0" ', 1)
        path = tmp_path / "package.3mf"
        path.write_bytes(zip_bytes(entries, compress=compressed))

        result = three_mf_bounds.bounds(
            path,
            face_cap=2_000_000,
            max_model_bytes=three_mf_native.max_model_bytes(),
            wall_seconds=60,
            cpu_seconds=60,
        )

        assert result is not None and result.preflight is not None
        answer = result.preflight.answer
        assert (package.UNITS[answer.unit], answer.printable) == (
            three_mf_native._preflight(path)
        )
        assert answer.printable == (False, *(True,) * (len(build) - 1))

    @pytest.mark.parametrize("declaration", [b"<!DOCTYPE", b"<!ENTITY"])
    def test_keeps_a_declaration_at_a_mesh_boundary(self, declaration):
        data = b'<vertex x="0"/>' * 4 + declaration + b' x><item objectid="1"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            with pytest.raises(three_mf_native.NativeUnavailable) as caught:
                three_mf_native._scan_part(archive, archive.getinfo(PART), whole=True)

        assert caught.value.reason is NativeFallback.DOCUMENT_TYPE

    def test_external_part_stops_at_its_first_physical_window(self):
        data = b'<vertex x="0"/>' * 6 + b'<model xmlns="' + package.CORE_NS + b'"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            with pytest.raises(three_mf_native.NativeUnavailable) as caught:
                three_mf_native._scan_part(archive, archive.getinfo(PART), whole=False)

        assert caught.value.reason is NativeFallback.MODEL_BEYOND_WINDOW

    def test_places_items_in_build_order_after_the_mesh(self):
        payload = three_mf(
            build=((1, "1 0 0 0 1 0 0 0 1 20 30 0"), (1, None)), unit="centimeter"
        )
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = {entry.filename: entry for entry in archive.infolist()}
            placements = three_mf_plates._build_placements(archive, names)

        assert placements == {1: [(200.0, 300.0), (0.0, 0.0)]}

    def test_reads_a_file_backed_part_without_a_decoded_round_trip(
        self, tmp_path, monkeypatch
    ):
        path = tmp_path / "project.3mf"
        data = b"<model>" + b'<triangle v1="1"/>' * 16 + b"<build/></model>"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            with archive.open(PART, "w", force_zip64=True) as member:
                member.write(data)
            archive.writestr("other", b"unrelated")

        with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as reference:
            expected = list(package.windows(reference, reference.getinfo(PART)))

        def unexpected(*args, **kwargs):
            pytest.fail("the complete XML crossed into Python")

        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(PART)
            with monkeypatch.context() as native:
                native.setattr(zipfile.ZipExtFile, "read", unexpected)
                native.setattr(zipfile.ZipExtFile, "read1", unexpected)
                assert list(package.windows(archive, info, chunk_bytes=64)) == expected
                assert (
                    b"".join(package.markup_windows(archive, info))
                    == b"<model><build/></model>"
                )
            assert archive.read("other") == b"unrelated"

    @pytest.mark.parametrize("damage", ["crc", "length", "name"])
    def test_refuses_damaged_file_backed_parts(self, tmp_path, damage):
        path = tmp_path / "damaged.3mf"
        raw = zip_bytes({PART: b"<model/>" * 24}, compress=True)
        if damage == "name":
            raw = raw.replace(PART.encode(), PART.upper().encode(), 1)
        path.write_bytes(raw)
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(PART)
            if damage == "crc":
                info.CRC ^= 1
            if damage == "length":
                info.file_size += 1
            with pytest.raises((package.Ambiguous, zipfile.BadZipFile)):
                list(package.windows(archive, info))

    def test_stops_a_compressed_probe_at_its_first_mesh_window(self, tmp_path):
        path = tmp_path / "external.3mf"
        data = b'<vertex x="0"/>' * 512 + b"<model/>"
        path.write_bytes(zip_bytes({PART: data}, compress=True))
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(PART)
            info.CRC ^= 1
            # A partial probe sees neither later markup nor the CRC at EOF.
            assert list(package.markup_windows(archive, info, whole=False)) == []
            with pytest.raises((package.Ambiguous, zipfile.BadZipFile)):
                list(package.markup_windows(archive, info))

    @pytest.mark.parametrize("overlong", [True, False])
    def test_interrupts_compressed_admission_between_windows(
        self, tmp_path, monkeypatch, overlong
    ):
        path = tmp_path / "admission.3mf"
        monkeypatch.setattr(package, "_MAX_CARRY_BYTES", 32)
        data = b"<model>" + (
            b"<vertex " + b"0" * 150 if overlong else b'<vertex x="0"/>' * 10
        )
        path.write_bytes(zip_bytes({PART: data}, compress=True))
        calls = 0

        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise TimeoutError("cancelled")

        with zipfile.ZipFile(path) as archive:
            windows = package.windows(
                archive, archive.getinfo(PART), checkpoint=checkpoint, chunk_bytes=64
            )
            first = next(windows)
            assert isinstance(first, bytes) and first.startswith(b"<model>")
            with pytest.raises(package.Ambiguous if overlong else TimeoutError):
                next(windows)
            assert calls == (1 if overlong else 2)

    def test_reads_compressed_parts_without_positional_io(self, tmp_path, monkeypatch):
        data = b"<model><build/></model>"
        path = tmp_path / "portable.3mf"
        path.write_bytes(zip_bytes({PART: data}, compress=True))
        monkeypatch.delattr(os, "pread", raising=False)

        with zipfile.ZipFile(path) as archive:
            markup = b"".join(package.markup_windows(archive, archive.getinfo(PART)))

        assert markup == data

    @pytest.mark.parametrize("stored", [True, False])
    def test_keeps_the_archive_reader_for_unsupported_inputs(
        self, tmp_path, stored, monkeypatch
    ):
        data = b"<model><build/></model>"
        raw = zip_bytes({PART: data}, compress=not stored)
        path = tmp_path / "stored.3mf"
        path.write_bytes(raw)
        module = package._MESH_WINDOW.module()
        assert module is not None

        def unexpected(*args):
            pytest.fail("unsupported archive entered the native inflater")

        monkeypatch.setattr(module, "DeflatedMeshWindows", unexpected)
        with zipfile.ZipFile(path if stored else io.BytesIO(raw)) as archive:
            assert (
                b"".join(package.markup_windows(archive, archive.getinfo(PART))) == data
            )
