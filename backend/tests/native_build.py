"""Build ``printstash_native`` for the tests once per source, not once per checkout.

The crate takes over two minutes of processor time to compile. Every new worktree
and five jobs of the pull request workflow compiled the same sources. A finished
module is kept in the user's cache under a key of all that decides its content:
the sources, the lock file, the compiler and the build environment.

``python -m tests.native_build`` prints that key for the workflow's own cache.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from tests.paths import BACKEND_DIR

CRATES = (BACKEND_DIR / "rust", BACKEND_DIR / "packages" / "printstash-3mf")
BUILD_ENVIRONMENT = (
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "CARGO_BUILD_",
    "CARGO_PROFILE_",
)


def tool(name: str) -> str:
    """A command of the Rust toolchain, or an error that names what to install."""
    found = shutil.which(name) or str(Path.home() / ".cargo" / "bin" / name)
    if not Path(found).is_file():
        raise FileNotFoundError(
            f"{name} is required to build printstash_native from backend/rust for the "
            "native render tests; install the Rust toolchain (rustup.rs)."
        )
    return found


def compiler() -> str:
    return subprocess.run(
        [tool("rustc"), "-vV"],
        cwd=CRATES[0],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout


def source_key(
    crates: Iterable[Path], compiler: str, environment: Mapping[str, str]
) -> str:
    """The same key means the same module."""
    digest = hashlib.sha256()

    def add(name: str, content: bytes) -> None:
        digest.update(f"{name}\0{len(content)}\0".encode())
        digest.update(content)

    add("compiler", compiler.encode())
    add("platform", f"{sys.platform}-{platform.machine()}".encode())
    for name in sorted(environment):
        if name.startswith(BUILD_ENVIRONMENT):
            add(name, environment[name].encode())
    for crate in crates:
        manifests = [crate / "Cargo.toml", crate / "Cargo.lock"]
        sources = sorted(path for path in (crate / "src").rglob("*") if path.is_file())
        for file in [*manifests, *sources]:
            add(f"{crate.name}/{file.relative_to(crate)}", file.read_bytes())
    return digest.hexdigest()


def current_key() -> str:
    return source_key(CRATES, compiler(), os.environ)


def cache_directory() -> Path:
    root = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(root) / "printstash" / "native-tests"


def kept(directory: Path, key: str, build: Callable[[], Path]) -> Path:
    """The module kept for a key, built on its first use."""
    ready = directory / f"{key}.so"
    if ready.is_file():
        return ready
    built = build()
    directory.mkdir(parents=True, exist_ok=True)
    partial = directory / f"{key}.{os.getpid()}.partial"
    shutil.copy(built, partial)
    partial.replace(ready)
    return ready


if __name__ == "__main__":
    print(current_key())
