"""The native module the tests load always comes from the sources beside them.

A kept build that outlived a change to the crate would let the suite pass on code
that is no longer there, so everything that decides the module is part of its key.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.native_build import CRATES, kept, source_key

COMPILER = "rustc 1.100.0"


@pytest.fixture
def crates(tmp_path: Path) -> tuple[Path, Path]:
    made = tmp_path / "rust", tmp_path / "printstash-3mf"
    for crate in made:
        (crate / "src").mkdir(parents=True)
        (crate / "Cargo.toml").write_text("[package]\n")
        (crate / "Cargo.lock").write_text("version = 4\n")
        (crate / "src/lib.rs").write_text("pub fn one() {}\n")
    return made


@pytest.fixture
def built(tmp_path: Path) -> Path:
    module = tmp_path / "libprintstash_native.so"
    module.write_bytes(b"module")
    return module


class TestSourceKey:
    def test_is_stable_for_the_same_sources(self, crates):
        assert source_key(crates, COMPILER, {}) == source_key(crates, COMPILER, {})

    @pytest.mark.parametrize("crate", [0, 1], ids=["native", "canonical-3mf"])
    @pytest.mark.parametrize("file", ["Cargo.toml", "Cargo.lock", "src/lib.rs"])
    def test_follows_every_source(self, crates, crate, file):
        before = source_key(crates, COMPILER, {})

        (crates[crate] / file).write_text("changed\n")

        assert source_key(crates, COMPILER, {}) != before

    def test_follows_a_renamed_source(self, crates):
        before = source_key(crates, COMPILER, {})

        (crates[0] / "src/lib.rs").rename(crates[0] / "src/kernels.rs")

        assert source_key(crates, COMPILER, {}) != before

    @pytest.mark.parametrize(
        ("compiler", "environment"),
        [
            pytest.param("rustc 1.101.0", {}, id="compiler"),
            pytest.param(COMPILER, {"RUSTFLAGS": "-Copt-level=0"}, id="flags"),
            pytest.param(COMPILER, {"CARGO_PROFILE_RELEASE_LTO": "on"}, id="profile"),
        ],
    )
    def test_follows_how_it_is_compiled(self, crates, compiler, environment):
        assert source_key(crates, compiler, environment) != source_key(
            crates, COMPILER, {}
        )

    def test_covers_every_crate_the_module_is_built_from(self):
        manifest = (CRATES[0] / "Cargo.toml").read_text(encoding="utf-8")
        beside = {
            (CRATES[0] / line.split('path = "')[1].split('"')[0]).resolve()
            for line in manifest.splitlines()
            if 'path = "' in line
        }

        assert beside == set(CRATES[1:])


class TestKept:
    def test_builds_a_key_once(self, tmp_path, built):
        kept(tmp_path / "cache", "key", lambda: built)

        again = kept(tmp_path / "cache", "key", lambda: pytest.fail("built again"))

        assert again.read_bytes() == b"module"

    def test_a_failed_build_keeps_nothing(self, tmp_path):
        def failing() -> Path:
            raise RuntimeError("cargo failed")

        with pytest.raises(RuntimeError):
            kept(tmp_path / "cache", "key", failing)

        assert not (tmp_path / "cache").exists()
