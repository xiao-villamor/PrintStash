"""The image's native module (``backend/rust``), built from source for tests.

The canonical 3MF writer has no Python fallback, so its tests run the same
crate the image installs. Cargo is a prerequisite of those tests: a missing
toolchain fails them, it never skips them.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests.paths import BACKEND_DIR

CRATE = BACKEND_DIR / "rust"
MODULE_FILE = "printstash_native.abi3.so"


def build_native(destination: Path) -> Path:
    """Build ``printstash_native`` and return a directory that imports it."""
    cargo = shutil.which("cargo")
    if cargo is None:
        raise RuntimeError(
            "cargo is required to build printstash_native (backend/rust) for the "
            "canonical 3MF tests; install a Rust toolchain"
        )
    try:
        subprocess.run(
            [cargo, "build", "--locked", "--features", "python", "--lib"],
            cwd=CRATE,
            env={**os.environ, "PYO3_PYTHON": sys.executable},
            check=True,
            timeout=900,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.stdout is not None:
            sys.stderr.write(exc.stdout)
        raise
    library = "libprintstash_native.dylib" if sys.platform == "darwin" else (
        "libprintstash_native.so"
    )
    shutil.copy2(CRATE / "target" / "debug" / library, destination / MODULE_FILE)
    return destination


if __name__ == "__main__":
    print(build_native(Path(sys.argv[1])))
