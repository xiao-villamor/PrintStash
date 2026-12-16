"""3MF structure bounds never fall below what the guarded reader will hold.

Native admission sizes a worker's hard memory ceiling from these bounds, so an
undercount would turn a package that reads today into a resource failure. Every
package the scanner cannot bound with certainty must report ``None`` and keep
the whole-pool claim.
"""

import io
import os
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from app.modules.media import three_mf_bounds, three_mf_package
from app.modules.media.three_mf_bounds import ThreeMFBounds, bounds
from tests.factories.content import zip_bytes
from tests.factories.geometry import tetrahedron, three_mf
from tests.factories.three_mf_pilot import opc_package

PRODUCTION = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
MATERIALS = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"
FACE_CAP = 2_000_000
PART_LINK = (
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="part" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"'
    b' Target="/3D/Objects/part.model"/></Relationships>'
)


def _bounds(path, **overrides):
    options = {
        "face_cap": FACE_CAP,
        "max_model_bytes": 256 * 1024 * 1024,
        "wall_seconds": 60.0,
        "cpu_seconds": 60.0,
        **overrides,
    }
    return bounds(path, **options)


def _write(tmp_path, payload: bytes):
    path = tmp_path / "package.3mf"
    path.write_bytes(payload)
    return path


def _root(payload: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.read("3D/3dmodel.model")


def _with_external_part(part: bytes, *, linked: bool = True) -> bytes:
    """A root that places object 7 from ``3D/Objects/part.model``.

    Producers link every part from the root's relationships; ``linked=False``
    leaves only the production path to it.
    """
    extras = {"3D/Objects/part.model": part}
    if linked:
        extras["3D/_rels/3dmodel.model.rels"] = PART_LINK
    return three_mf(
        meshes={},
        assemblies={2: [(7, None)]},
        build=((2, None),),
        external_paths={7: "/3D/Objects/part.model"},
        extras=extras,
    )


class TestBounds:
    def test_counts_every_triangle_of_a_placed_object(self, tmp_path):
        result = _bounds(_write(tmp_path, three_mf()))

        assert result is not None
        assert result.placed_faces >= len(tetrahedron().faces)

    def test_counts_a_component_once_per_placement(self, tmp_path):
        single = _bounds(_write(tmp_path, three_mf()))
        payload = three_mf(
            assemblies={2: [(1, None), (1, "1 0 0 0 1 0 0 0 1 20 0 0")]},
            build=((2, None), (2, "1 0 0 0 1 0 0 0 1 0 40 0")),
        )

        repeated = _bounds(_write(tmp_path, payload))

        assert single is not None
        assert repeated == ThreeMFBounds(
            repeated.reached_model_bytes,
            4 * single.placed_faces,
            lib3mf_readable=True,
            preflight=repeated.preflight,
        )

    def test_follows_a_production_path_into_another_part(self, tmp_path):
        external = three_mf(meshes={7: tetrahedron()}, build=())
        payload = three_mf(
            meshes={},
            assemblies={2: [(7, None)]},
            build=((2, None),),
            external_paths={7: "/3D/Objects/part.model"},
            extras={"3D/Objects/part.model": _root(external)},
        )

        result = _bounds(_write(tmp_path, payload))

        assert result is not None
        assert result.placed_faces >= len(tetrahedron().faces)
        assert result.reached_model_bytes == len(_root(payload)) + len(_root(external))

    def test_ignores_a_path_attribute_outside_the_production_namespace(self, tmp_path):
        payload = (
            _root(three_mf())
            .replace(b"<model ", b'<model xmlns:x="urn:other" ', 1)
            .replace(b"<item ", b'<item x:path="/3D/missing.model" ', 1)
        )

        result = _bounds(
            _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
        )

        assert result is not None
        assert result.placed_faces >= len(tetrahedron().faces)

    def test_excludes_unreached_parts_from_reached_bytes(self, tmp_path):
        unreached = three_mf(meshes={9: tetrahedron()}, build=((9, None),))
        payload = three_mf(extras={"3D/Objects/unused.model": _root(unreached)})

        result = _bounds(_write(tmp_path, payload))

        assert result is not None
        assert result.reached_model_bytes == len(_root(payload))

    @pytest.mark.parametrize(
        "chunk", [1, 7, 13, 64, 257], ids=lambda size: f"window-{size}"
    )
    def test_counts_tags_split_across_read_windows(self, tmp_path, monkeypatch, chunk):
        payload = three_mf(
            assemblies={2: [(1, None), (1, None)]}, build=((2, None), (1, None))
        )
        whole = _bounds(_write(tmp_path, payload))
        monkeypatch.setattr(three_mf_package, "_CHUNK_BYTES", chunk)
        windowed = tmp_path / "windowed"
        windowed.mkdir()

        windowed_bounds = _bounds(_write(windowed, payload))

        # Each file has its own identity; what the scan proved is the same.
        assert whole is not None and windowed_bounds is not None
        assert replace(windowed_bounds, preflight=None) == replace(
            whole, preflight=None
        )
        assert windowed_bounds.preflight is not None and whole.preflight is not None
        assert windowed_bounds.preflight.answer == whole.preflight.answer

    def test_caps_placed_faces_one_above_the_face_cap(self, tmp_path):
        placements = tuple((1, None) for _ in range(50))

        result = _bounds(_write(tmp_path, three_mf(build=placements)), face_cap=10)

        assert result is not None
        assert result.placed_faces == 11

    def test_reads_the_root_named_by_the_package_relationship(self, tmp_path):
        payload = three_mf(
            model_part="3D/root.model", relationship_target="/3D/root.model"
        )

        result = _bounds(_write(tmp_path, payload))

        assert result is not None
        assert result.placed_faces >= len(tetrahedron().faces)

    def test_marks_a_plain_package_lib3mf_readable(self, tmp_path):
        result = _bounds(_write(tmp_path, three_mf()))

        assert result is not None
        assert result.lib3mf_readable

    def test_marks_a_production_part_with_its_own_build_lib3mf_readable(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=()))

        result = _bounds(_write(tmp_path, _with_external_part(part)))

        assert result is not None
        assert result.lib3mf_readable

    def test_leaves_a_production_part_without_a_build_to_the_xml_reader(self, tmp_path):
        # lib3mf refuses such a part, so the worker reads the package as XML
        # and the claim has to cover that reader.
        part = _root(three_mf(meshes={7: tetrahedron()}, build=())).replace(
            b"<build />", b""
        )

        result = _bounds(_write(tmp_path, _with_external_part(part)))

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_a_package_without_opc_entries_to_the_xml_reader(self, tmp_path):
        result = _bounds(_write(tmp_path, three_mf(opc=False)))

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_a_required_extension_to_the_xml_reader(self, tmp_path):
        payload = _root(three_mf()).replace(
            b"<model ",
            f'<model xmlns:m="{MATERIALS}" requiredextensions="m" '.encode(),
            1,
        )

        result = _bounds(
            _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
        )

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_a_part_the_root_does_not_link_to_the_xml_reader(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=()))

        result = _bounds(_write(tmp_path, _with_external_part(part, linked=False)))

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_parts_in_different_units_to_the_xml_reader(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=(), unit="inch"))

        result = _bounds(_write(tmp_path, _with_external_part(part)))

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_a_document_type_declaration_to_the_xml_reader(self, tmp_path):
        payload = b"<!DOCTYPE model>" + _root(three_mf())

        result = _bounds(
            _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
        )

        assert result is not None
        assert not result.lib3mf_readable

    def test_leaves_every_package_to_the_xml_reader_without_lib3mf(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(three_mf_bounds, "lib3mf_available", lambda: False)

        result = _bounds(_write(tmp_path, three_mf()))

        assert result is not None
        assert not result.lib3mf_readable

    def test_remembers_the_bounds_of_an_unchanged_file(self, tmp_path, monkeypatch):
        path = _write(tmp_path, three_mf())
        first = _bounds(path)

        def unread(*_args, **_kwargs):
            raise AssertionError("an unchanged package was scanned twice")

        monkeypatch.setattr(three_mf_package, "windows", unread)

        assert _bounds(path) == first

    def test_measures_a_changed_file_again(self, tmp_path):
        path = _write(tmp_path, three_mf())
        single = _bounds(path)
        path.write_bytes(three_mf(build=((1, None), (1, None))))

        repeated = _bounds(path)

        assert single is not None
        assert repeated is not None
        assert repeated.placed_faces == 2 * single.placed_faces

    def test_refuses_a_file_that_is_not_an_archive(self, tmp_path):
        assert _bounds(_write(tmp_path, b"PK not really")) is None

    def test_refuses_a_cyclic_component_graph(self, tmp_path):
        payload = three_mf(
            meshes={}, assemblies={2: [(3, None)], 3: [(2, None)]}, build=((2, None),)
        )

        assert _bounds(_write(tmp_path, payload)) is None

    def test_refuses_a_reference_to_a_missing_object(self, tmp_path):
        assert _bounds(_write(tmp_path, three_mf(build=((5, None),)))) is None

    def test_refuses_duplicate_object_ids(self, tmp_path):
        payload = _root(three_mf(meshes={1: tetrahedron(), 2: tetrahedron()})).replace(
            b'id="2"', b'id="1"'
        )

        assert (
            _bounds(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
            )
            is None
        )

    def test_refuses_a_path_that_escapes_the_package(self, tmp_path):
        payload = three_mf(
            meshes={},
            assemblies={2: [(7, None)]},
            build=((2, None),),
            external_paths={7: "/3D/../../part.model"},
        )

        assert _bounds(_write(tmp_path, payload)) is None

    def test_refuses_a_namespace_declared_below_the_model(self, tmp_path):
        payload = _root(three_mf()).replace(
            b"<item ", f'<item xmlns:p="{PRODUCTION}" '.encode(), 1
        )

        assert (
            _bounds(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
            )
            is None
        )

    def test_refuses_triangles_outside_any_object(self, tmp_path):
        payload = _root(three_mf()).replace(
            b"<resources>", b"<resources><!-- triangle -->", 1
        )

        assert (
            _bounds(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
            )
            is None
        )

    def test_refuses_two_root_relationships(self, tmp_path):
        relationship = (
            b'<Relationship Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"'
            b' Target="/3D/3dmodel.model" Id="r%d"/>'
        )
        rels = (
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + relationship % 1
            + relationship % 2
            + b"</Relationships>"
        )
        payload = zip_bytes(
            {"3D/3dmodel.model": _root(three_mf()), "_rels/.rels": rels}
        )

        assert _bounds(_write(tmp_path, payload)) is None

    def test_refuses_an_unterminated_tag_beyond_the_carry(self, tmp_path, monkeypatch):
        monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", 16)
        monkeypatch.setattr(three_mf_package, "_MAX_CARRY_BYTES", 32)
        payload = _root(three_mf()).replace(
            b"<item ", b'<item note="' + b"x" * 64 + b'" ', 1
        )

        assert (
            _bounds(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
            )
            is None
        )

    def test_refuses_model_bytes_over_the_reader_budget(self, tmp_path):
        payload = three_mf()

        assert _bounds(_write(tmp_path, payload), max_model_bytes=16) is None

    def test_refuses_a_part_compressed_beyond_the_reader_ratio(self, tmp_path):
        payload = _root(three_mf()).replace(
            b"<resources>", b"<resources>" + b" " * (4 * 1024 * 1024), 1
        )
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("3D/3dmodel.model", payload)

        assert _bounds(_write(tmp_path, archive.getvalue())) is None

    def test_refuses_more_entries_than_the_reader_accepts(self, tmp_path):
        entries = {f"Metadata/{index}.txt": b"" for index in range(4096)}
        payload = zip_bytes({"3D/3dmodel.model": _root(three_mf()), **entries})

        assert _bounds(_write(tmp_path, payload)) is None

    def test_stops_when_the_cpu_budget_runs_out(self, tmp_path, monkeypatch):
        clock = iter([0.0, 10.0])
        monkeypatch.setattr(
            three_mf_bounds.time, "thread_time", lambda: next(clock, 10.0)
        )

        assert _bounds(_write(tmp_path, three_mf()), cpu_seconds=1.0) is None

    def test_stops_when_the_wall_budget_runs_out(self, tmp_path, monkeypatch):
        clock = iter([0.0, 10.0])
        monkeypatch.setattr(
            three_mf_bounds.time, "monotonic", lambda: next(clock, 10.0)
        )

        assert _bounds(_write(tmp_path, three_mf()), wall_seconds=1.0) is None


class TestArchivePreflight:
    def test_leaves_oversized_central_directory_for_guarded_reader(self, tmp_path):
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w") as archive:
            archive.writestr("3D/3dmodel.model", _root(three_mf()))
            for index in range(33):
                entry = zipfile.ZipInfo(f"metadata/{index}")
                entry.comment = b"x" * 65_535
                archive.writestr(entry, b"")
        path = _write(tmp_path, archive_bytes.getvalue())

        assert _bounds(path) is None

    @pytest.mark.parametrize(
        "codec",
        [
            pytest.param(zipfile.ZIP_BZIP2, id="bzip2"),
            pytest.param(zipfile.ZIP_LZMA, id="lzma"),
        ],
    )
    def test_leaves_model_codecs_with_unbounded_decoder_memory_for_the_worker(
        self, tmp_path, codec
    ):
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w", compression=codec) as archive:
            archive.writestr("3D/3dmodel.model", _root(three_mf()))

        assert _bounds(_write(tmp_path, archive_bytes.getvalue())) is None

    def test_leaves_corrupt_deflate_data_for_the_worker(self, tmp_path):
        path = _write(tmp_path, zip_bytes({"3D/3dmodel.model": _root(three_mf())}))
        data = bytearray(path.read_bytes())
        offset = 30 + len("3D/3dmodel.model")
        data[offset] = 0xFF  # Reserved DEFLATE block type.
        path.write_bytes(data)

        assert _bounds(path) is None

    def test_streamed_deflate_bounds_match_the_stored_part(self, tmp_path, monkeypatch):
        monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", 97)
        root = _root(
            three_mf(assemblies={2: [(1, None), (1, None)]}, build=((2, None),))
        )
        entries = {"3D/3dmodel.model": root}
        stored = _bounds(_write(tmp_path, zip_bytes(entries, compress=False)))
        deflated = _bounds(_write(tmp_path, zip_bytes(entries)))

        assert deflated is not None and stored is not None
        assert replace(deflated, preflight=None) == replace(stored, preflight=None)
        assert deflated.placed_faces >= 8

    def test_rechecks_a_changed_archive_with_the_same_mtime(self, tmp_path):
        model = _root(three_mf())
        path = _write(tmp_path, zip_bytes({"3D/3dmodel.model": model}, compress=False))
        before = path.stat()
        assert _bounds(path) is not None

        path.write_bytes(
            zip_bytes({"3D/3dmodel.model": bytes(len(model))}, compress=False)
        )
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        # Simulate both writes landing in a single filesystem clock tick.
        assert path.stat().st_size == before.st_size
        assert _bounds(_SameStatPath(path, before)) is None


class _SameStatPath(Path):
    """A real path on a filesystem that could not distinguish two writes."""

    def __init__(self, path, stat):
        super().__init__(path)
        self._stat = stat

    def stat(self, **kwargs):
        return self._stat


def _model(model: bytes) -> bytes:
    return opc_package(zip_bytes({"3D/3dmodel.model": model}))


def _printability(*flags: bytes) -> bytes:
    """A root with one build item per flag; an empty flag leaves the default."""
    head, *items = _root(three_mf(build=((1, None),) * len(flags))).split(b"<item ")
    return head + b"".join(
        b"<item " + flag + item for flag, item in zip(flags, items, strict=True)
    )


# Packages by what the worker preflight decides; ``None`` where it declines.
_PREFLIGHT_PACKAGES = {
    "plain": lambda: three_mf(),
    "inch": lambda: three_mf(unit="inch"),
    "printability": lambda: _model(
        _printability(b'printable="0" ', b"", b'printable="true" ', b'printable="no" ')
    ),
    "prefixed-item": lambda: _model(
        _root(three_mf())
        .replace(
            b"<model ",
            f'<model xmlns:c="{three_mf_package.CORE_NS.decode()}" '.encode(),
            1,
        )
        .replace(b"<item ", b'<c:item printable="0" ', 1),
    ),
    "production-part": lambda: _with_external_part(
        _root(three_mf(meshes={7: tetrahedron()}, build=()))
    ),
    "unlinked-part": lambda: _with_external_part(
        _root(three_mf(meshes={7: tetrahedron()}, build=())), linked=False
    ),
    "part-without-build": lambda: _with_external_part(
        _root(three_mf(meshes={7: tetrahedron()}, build=())).replace(b"<build />", b"")
    ),
    "relationship-root": lambda: three_mf(
        model_part="3D/root.model", relationship_target="/3D/root.model"
    ),
    "not-opc": lambda: three_mf(opc=False),
    "mixed-units": lambda: _with_external_part(
        _root(three_mf(meshes={7: tetrahedron()}, build=(), unit="inch"))
    ),
    "document-type": lambda: _model(b"<!DOCTYPE model>" + _root(three_mf())),
    "entity-in-part": lambda: _with_external_part(
        _root(three_mf(meshes={7: tetrahedron()}, build=())).replace(
            b"<resources", b"<!ENTITY e 'x'><resources", 1
        )
    ),
    "required-extension": lambda: _model(
        _root(three_mf()).replace(
            b"<model ",
            f'<model xmlns:m="{MATERIALS}" requiredextensions="m" '.encode(),
            1,
        ),
    ),
    "item-before-model": lambda: _model(b'<item objectid="1"/>' + _root(three_mf())),
    "second-model": lambda: _model(_root(three_mf()) + _root(three_mf())),
    "unclosed-item": lambda: _model(
        _root(three_mf()).replace(b"<item ", b'<item note="a<b" ', 1)
    ),
}


class TestAdmittedPreflight:
    """Admission proves the worker preflight's answer, or proves nothing.

    The worker trusts an admitted answer instead of scanning, so every answer
    admission carries must be exactly the one the preflight would give.
    """

    @pytest.mark.parametrize("scan_chunk", [7, 97, None], ids=lambda c: f"scan-{c}")
    @pytest.mark.parametrize("package", list(_PREFLIGHT_PACKAGES), ids=str)
    def test_carries_only_the_answer_the_worker_preflight_gives(
        self, tmp_path, monkeypatch, package, scan_chunk
    ):
        from app.modules.media import three_mf_native

        # Admission and the worker cut their windows at different offsets.
        monkeypatch.setattr(three_mf_package, "_CHUNK_BYTES", 61)
        if scan_chunk is not None:
            monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", scan_chunk)
        path = _write(tmp_path, _PREFLIGHT_PACKAGES[package]())
        try:
            expected = three_mf_native._preflight(path)
        except three_mf_native.NativeUnavailable:
            expected = None

        result = _bounds(path, max_model_bytes=three_mf_native.max_model_bytes())

        if result is not None and result.preflight is not None:
            answer = result.preflight.answer
            assert (
                three_mf_package.UNITS[answer.unit],
                answer.printable,
            ) == expected
        if expected is None:
            assert result is None or result.preflight is None

    @pytest.mark.parametrize(
        "package",
        [
            "plain",
            "inch",
            "printability",
            "prefixed-item",
            "relationship-root",
        ],
        ids=str,
    )
    def test_proves_the_answer_for_packages_the_preflight_reads(
        self, tmp_path, package
    ):
        from app.modules.media import three_mf_native

        path = _write(tmp_path, _PREFLIGHT_PACKAGES[package]())

        result = _bounds(path, max_model_bytes=three_mf_native.max_model_bytes())

        assert result is not None and result.preflight is not None
        stat = path.stat()
        assert result.preflight.source == three_mf_native.source_identity(stat)
        assert result.preflight.max_model_bytes == three_mf_native.max_model_bytes()
        with zipfile.ZipFile(path) as archive:
            assert result.preflight.directory == three_mf_package.directory_digest(
                archive
            )

    def test_reads_build_item_printability_in_document_order(self, tmp_path):
        path = _write(tmp_path, _PREFLIGHT_PACKAGES["printability"]())

        result = _bounds(path)

        assert result is not None and result.preflight is not None
        assert result.preflight.answer.printable == (False, True, True, False)

    @pytest.mark.parametrize(
        "package", ["production-part", "unlinked-part", "part-without-build"], ids=str
    )
    def test_leaves_a_package_with_several_model_parts_to_the_worker(
        self, tmp_path, package
    ):
        # The worker reads parts other than the root through their first
        # window only; it keeps its own preflight for every such package.
        path = _write(tmp_path, _PREFLIGHT_PACKAGES[package]())

        result = _bounds(path)

        assert result is not None and result.preflight is None

    def test_leaves_an_unused_second_model_part_to_the_worker(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=()))
        path = _write(tmp_path, three_mf(extras={"3D/Objects/unused.model": part}))

        result = _bounds(path)

        assert result is not None and result.preflight is None

    def test_leaves_an_unclosed_build_item_to_the_worker(self, tmp_path):
        path = _write(tmp_path, _PREFLIGHT_PACKAGES["unclosed-item"]())

        result = _bounds(path)

        assert result is not None and result.preflight is None

    def test_leaves_a_build_larger_than_the_worker_argument_carries(self, tmp_path):
        from app.modules.media import three_mf_native

        limit = three_mf_native.MAX_ADMITTED_ITEMS
        carried = _bounds(_write(tmp_path, three_mf(build=((1, None),) * limit)))
        larger = tmp_path / "larger"
        larger.mkdir()

        result = _bounds(_write(larger, three_mf(build=((1, None),) * (limit + 1))))

        assert carried is not None and carried.preflight is not None
        assert result is not None and result.preflight is None

    def test_leaves_a_file_that_changed_while_it_was_scanned(
        self, tmp_path, monkeypatch
    ):
        path = _write(tmp_path, three_mf())
        scan = three_mf_bounds._scan_part

        def rewritten(*args, **kwargs):
            measured = scan(*args, **kwargs)
            before = path.stat()
            path.write_bytes(path.read_bytes())
            # A rewrite in a later clock tick than the original write.
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
            return measured

        monkeypatch.setattr(three_mf_bounds, "_scan_part", rewritten)

        result = _bounds(path)

        assert result is not None
        assert result.preflight is None

    def test_leaves_a_pre_epoch_timestamp_to_the_worker(self, tmp_path):
        path = _write(tmp_path, three_mf())
        os.utime(path, ns=(0, -1_000_000_000))

        result = _bounds(path)

        assert result is not None
        assert result.preflight is None

    def test_carries_nothing_without_lib3mf(self, tmp_path, monkeypatch):
        monkeypatch.setattr(three_mf_bounds, "lib3mf_available", lambda: False)

        result = _bounds(_write(tmp_path, three_mf()))

        assert result is not None and result.preflight is None


class TestRemembered:
    def test_returns_the_bounds_of_an_unchanged_file(self, tmp_path):
        path = _write(tmp_path, three_mf())
        measured = _bounds(path)

        assert (
            three_mf_bounds.remembered(
                path, face_cap=FACE_CAP, max_model_bytes=256 * 1024 * 1024
            )
            == measured
        )

    def test_never_scans(self, tmp_path, monkeypatch):
        def unread(*_args, **_kwargs):
            raise AssertionError("a lookup scanned the package")

        monkeypatch.setattr(three_mf_package, "windows", unread)
        path = _write(tmp_path, three_mf())

        assert (
            three_mf_bounds.remembered(
                path, face_cap=FACE_CAP, max_model_bytes=256 * 1024 * 1024
            )
            is None
        )

    def test_forgets_a_changed_file(self, tmp_path):
        path = _write(tmp_path, three_mf())
        assert _bounds(path) is not None
        path.write_bytes(three_mf(unit="inch"))

        assert (
            three_mf_bounds.remembered(
                path, face_cap=FACE_CAP, max_model_bytes=256 * 1024 * 1024
            )
            is None
        )

    @pytest.mark.parametrize("broken", [False, True], ids=["changed-crc", "broken-zip"])
    def test_forgets_a_rewrite_with_identical_stat_fields(self, tmp_path, broken):
        with zipfile.ZipFile(io.BytesIO(three_mf())) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        path = _write(tmp_path, zip_bytes(entries, compress=False))
        before = path.stat()
        measured = _bounds(path)
        assert measured is not None and measured.preflight is not None
        entries["3D/3dmodel.model"] = _root(three_mf()).replace(
            b"millimeter", b"centimeter"
        )
        assert b"centimeter" in entries["3D/3dmodel.model"]
        path.write_bytes(
            bytes(before.st_size) if broken else zip_bytes(entries, compress=False)
        )
        assert path.stat().st_size == before.st_size

        assert (
            three_mf_bounds.remembered(
                _SameStatPath(path, before),
                face_cap=FACE_CAP,
                max_model_bytes=256 * 1024 * 1024,
            )
            is None
        )

    def test_answers_only_for_the_same_limits(self, tmp_path):
        path = _write(tmp_path, three_mf())
        assert _bounds(path) is not None

        assert (
            three_mf_bounds.remembered(
                path, face_cap=FACE_CAP, max_model_bytes=1024 * 1024
            )
            is None
        )

    def test_a_missing_file_has_no_bounds(self, tmp_path):
        assert (
            three_mf_bounds.remembered(
                tmp_path / "missing.3mf",
                face_cap=FACE_CAP,
                max_model_bytes=256 * 1024 * 1024,
            )
            is None
        )
