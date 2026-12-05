"""Build ``printstash_native`` (``backend/rust``) for tests that exercise it.

The image installs the module; a test run builds the same crate with cargo,
once per worker, so the native path is verified wherever the suite runs. A
missing toolchain is an error naming it, never a skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.modules.media import native_render
from tests.paths import BACKEND_DIR

CRATE = BACKEND_DIR / "rust"


def _cargo() -> str:
    found = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
    if not Path(found).is_file():
        pytest.fail(
            "cargo is required to build printstash_native from backend/rust for the "
            "native render tests; install the Rust toolchain (rustup.rs)."
        )
    return found


@pytest.fixture(scope="session")
def native_extension_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory holding a freshly built ``printstash_native.abi3.so``."""
    target = Path(os.environ.get("CARGO_TARGET_DIR", CRATE / "target"))
    build = subprocess.run(
        [_cargo(), "build", "--locked", "--release", "--features", "python", "--lib"],
        cwd=CRATE,
        env={
            **os.environ,
            "PYO3_PYTHON": sys.executable,
            "CARGO_TARGET_DIR": str(target),
        },
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if build.returncode != 0:
        pytest.fail(f"building printstash_native failed:\n{build.stderr[-4000:]}")
    directory = tmp_path_factory.mktemp("native-extension")
    shutil.copy(
        target / "release" / "libprintstash_native.so",
        directory / "printstash_native.abi3.so",
    )
    return directory


def _fresh_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
    monkeypatch.setattr(native_render, "_module", None)
    monkeypatch.setattr(native_render, "_verified", {})


@pytest.fixture
def with_native_extension(
    monkeypatch: pytest.MonkeyPatch, native_extension_dir: Path
) -> Iterator[Path]:
    """This process and the workers it starts can import the built module."""
    monkeypatch.syspath_prepend(str(native_extension_dir))
    monkeypatch.delitem(sys.modules, "printstash_native", raising=False)
    inherited = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(filter(None, [str(native_extension_dir), inherited])),
    )
    _fresh_adapter(monkeypatch)
    yield native_extension_dir


@pytest.fixture
def without_native_extension(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Neither this process nor its workers can import the module."""
    monkeypatch.setitem(sys.modules, "printstash_native", None)
    inherited = os.environ.get("PYTHONPATH")
    if inherited:
        monkeypatch.setenv(
            "PYTHONPATH",
            os.pathsep.join(
                part
                for part in inherited.split(os.pathsep)
                if not (Path(part) / "printstash_native.abi3.so").exists()
            ),
        )
    _fresh_adapter(monkeypatch)
    yield
