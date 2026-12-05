"""Load the optional PyO3 module and verify it reads a ZIP passed as a Path."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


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


if __name__ == "__main__":
    main()
