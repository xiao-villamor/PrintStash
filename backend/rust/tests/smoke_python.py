"""Load the optional PyO3 module and verify it reads a ZIP passed as a Path."""

import sys
import tempfile
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def selectors(source):
    with ZipFile(source) as archive:
        return [
            (
                index,
                member.orig_filename,
                member.file_size,
                member.compress_size,
                member.CRC,
            )
            for index, member in enumerate(archive.infolist())
        ]


def must_raise(error_type, operation):
    try:
        operation()
    except error_type:
        return
    raise AssertionError(f"expected {error_type.__name__}")


def verify_selection(module, source, payload):
    entries = selectors(source)
    result = module.verify_zip_selection(source, entries, 1, 4096, 4096, lambda: None)
    assert result == [sha256(payload).hexdigest()]
    must_raise(
        OSError,
        lambda: module.verify_zip_selection(
            source, entries, 1, len(payload) - 1, 4096, lambda: None
        ),
    )
    must_raise(
        OSError,
        lambda: module.verify_zip_selection(
            source, entries, 1, 4096, len(payload) - 1, lambda: None
        ),
    )

    class Cancelled(Exception):
        pass

    calls = 0

    def cancel_during_read():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise Cancelled

    must_raise(
        Cancelled,
        lambda: module.verify_zip_selection(
            source, entries, 1, 4096, 4096, cancel_during_read
        ),
    )

    corrupt = bytearray(source.read_bytes())
    central = corrupt.index(b"PK\x01\x02")
    corrupt[14] ^= 1
    corrupt[central + 16] ^= 1
    source.write_bytes(corrupt)
    must_raise(
        OSError,
        lambda: module.verify_zip_selection(
            source, selectors(source), 1, 4096, 4096, lambda: None
        ),
    )


def main():
    spec = spec_from_file_location("printstash_native", Path(sys.argv[1]).resolve())
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "fixture.zip"
        payload = b"solid fixture\nendsolid fixture\n"
        with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("fixture.stl", payload)
        assert module.visit_zip_fixture(source) == len(payload)
        verify_selection(module, source, payload)


if __name__ == "__main__":
    main()
