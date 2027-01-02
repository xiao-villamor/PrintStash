"""Build ``printstash_native`` (``backend/rust``) for tests that exercise it.

The image installs the module; a test run builds the same crate with cargo, or
takes the one ``tests/native_build.py`` kept from the same sources, so the native
path is verified wherever the suite runs. A missing toolchain is an error naming
it, never a skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.modules.media import native_entry, native_render
from tests import native_build
from tests.paths import BACKEND_DIR

CRATE = BACKEND_DIR / "rust"


def _build() -> Path:
    target = Path(os.environ.get("CARGO_TARGET_DIR", CRATE / "target"))
    build = subprocess.run(
        [
            native_build.tool("cargo"),
            *("build", "--locked", "--release", "--features", "python", "--lib"),
        ],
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
    return target / "release" / "libprintstash_native.so"


@pytest.fixture(scope="session")
def native_extension_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory holding ``printstash_native.abi3.so`` built from this checkout."""
    module = native_build.kept(
        native_build.cache_directory(), native_build.current_key(), _build
    )
    directory = tmp_path_factory.mktemp("native-extension")
    shutil.copy(module, directory / "printstash_native.abi3.so")
    return directory


def _fresh_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
    monkeypatch.setattr(native_render, "_module", None)
    monkeypatch.setattr(native_render, "_template_checks", None)
    monkeypatch.setattr(native_render, "_verified", {})


@contextmanager
def importable(monkeypatch: pytest.MonkeyPatch, directory: Path) -> Generator[None]:
    """``printstash_native`` from ``directory``, here and in started workers.

    The module leaves ``sys.modules`` and every adapter with the block. ``monkeypatch.delitem``
    records nothing for a key that is absent, so a module imported inside the
    block used to stay loaded, and later tests in the worker rendered through
    the native kernels instead of the NumPy reference they spy on.
    """
    with monkeypatch.context() as scoped:
        _fresh_adapter(scoped)
        scoped.syspath_prepend(str(directory))
        inherited = os.environ.get("PYTHONPATH")
        scoped.setenv(
            "PYTHONPATH", os.pathsep.join(filter(None, [str(directory), inherited]))
        )
        scoped.delitem(sys.modules, "printstash_native", raising=False)
        try:
            yield
        finally:
            loaded = sys.modules.pop("printstash_native", None)
            if loaded is not None:
                _forget(loaded)


def _forget(module: object) -> None:
    """Unload ``module`` from every adapter that loaded it inside the block.

    A fixture patches the adapters its test needs, but code under test may load
    another one, such as the viewer mesh encoder a work source asks about. That
    adapter would keep the module for every later test in the worker.
    """
    for name, owner in list(sys.modules.items()):
        if owner is None or not name.startswith("app."):
            continue
        for value in vars(owner).values():
            if isinstance(value, native_entry.NativeEntry) and value._module is module:
                value._module = native_entry._UNLOADED


@pytest.fixture
def with_native_extension(
    monkeypatch: pytest.MonkeyPatch, native_extension_dir: Path
) -> Iterator[Path]:
    """This process and the workers it starts can import the built module."""
    with importable(monkeypatch, native_extension_dir):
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
