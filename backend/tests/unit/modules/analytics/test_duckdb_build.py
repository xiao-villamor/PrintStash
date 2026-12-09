"""DuckDB's PyPI wheel needs x86-64-v3; an older CPU gets the baseline build.

The x86-64 wheel of DuckDB 2.x executes AVX2, BMI2 and FMA instructions
without runtime dispatch, so importing it on an older CPU kills the process
with SIGILL (issue #769). glibc's loader reports the CPU level; the image's
baseline build is recognized by its marker file.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.analytics import duckdb_build

# ``ld.so --help`` on a Haswell or newer host.
CURRENT_CPU = """\
Shared library search path:
  (libraries located via /etc/ld.so.cache)
  /lib/x86_64-linux-gnu (system search path)

Subdirectories of glibc-hwcaps directories, in priority order:
  x86-64-v4
  x86-64-v3 (supported, searched)
  x86-64-v2 (supported, searched)
"""
# The reporter's Sandy Bridge Xeon E5-1650: AVX but no AVX2.
SANDY_BRIDGE = """\
Subdirectories of glibc-hwcaps directories, in priority order:
  x86-64-v4
  x86-64-v3
  x86-64-v2 (supported, searched)

Legacy HWCAP subdirectories under library search path directories:
  haswell (AT_PLATFORM; supported, searched)
"""


@pytest.fixture
def x86_64_linux(monkeypatch, tmp_path):
    """A Linux x86-64 host whose loader prints the help text a test assigns."""
    loader = tmp_path / "ld-linux-x86-64.so.2"
    loader.touch()
    output = {"stdout": CURRENT_CPU}
    calls: list[list[str]] = []

    def run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=output["stdout"])

    monkeypatch.setattr(duckdb_build.sys, "platform", "linux")
    monkeypatch.setattr(duckdb_build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(duckdb_build, "_X86_64_LOADER", loader)
    monkeypatch.setattr(duckdb_build.subprocess, "run", run)
    duckdb_build.cpu_below_x86_64_v3.cache_clear()
    yield SimpleNamespace(output=output, calls=calls, loader=loader)
    duckdb_build.cpu_below_x86_64_v3.cache_clear()


def _install(root: Path, *, marker: bool) -> Path:
    package = root / "duckdb"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    if marker:
        (root / duckdb_build.BASELINE_MARKER).touch()
    return package / "__init__.py"


class TestSupportedHwcaps:
    def test_lists_only_the_levels_marked_supported(self) -> None:
        assert duckdb_build.supported_hwcaps(CURRENT_CPU) == {"x86-64-v3", "x86-64-v2"}

    def test_stops_at_the_next_section(self) -> None:
        assert duckdb_build.supported_hwcaps(SANDY_BRIDGE) == {"x86-64-v2"}

    def test_refuses_a_loader_without_hwcaps(self) -> None:
        with pytest.raises(ValueError, match="glibc-hwcaps"):
            duckdb_build.supported_hwcaps("Usage: ld.so [OPTION]...\n")

    @pytest.mark.parametrize(
        "loader",
        [path for path in (Path("/lib64/ld-linux-x86-64.so.2"),) if path.is_file()],
    )
    def test_reads_this_hosts_loader(self, loader: Path) -> None:
        import subprocess

        output = subprocess.run(
            [str(loader), "--help"], capture_output=True, check=True, text=True
        ).stdout

        # The parse must never fail on the real format of the installed glibc.
        assert duckdb_build.supported_hwcaps(output) <= {
            "x86-64-v2",
            "x86-64-v3",
            "x86-64-v4",
        }


class TestCpuLevel:
    def test_a_current_cpu_runs_the_pypi_wheel(self, x86_64_linux) -> None:
        assert duckdb_build.cpu_below_x86_64_v3() is False
        assert x86_64_linux.calls == [[str(x86_64_linux.loader), "--help"]]

    def test_a_cpu_without_avx2_is_below_v3(self, x86_64_linux) -> None:
        x86_64_linux.output["stdout"] = SANDY_BRIDGE

        assert duckdb_build.cpu_below_x86_64_v3() is True

    def test_asks_the_loader_once_per_process(self, x86_64_linux) -> None:
        duckdb_build.cpu_below_x86_64_v3()
        duckdb_build.cpu_below_x86_64_v3()

        assert len(x86_64_linux.calls) == 1

    def test_arm64_has_no_x86_level(self, x86_64_linux, monkeypatch) -> None:
        monkeypatch.setattr(duckdb_build.platform, "machine", lambda: "aarch64")

        assert duckdb_build.cpu_below_x86_64_v3() is False
        assert x86_64_linux.calls == []

    def test_a_host_without_glibcs_loader_is_not_judged(
        self, x86_64_linux, tmp_path
    ) -> None:
        x86_64_linux.loader.unlink()

        assert duckdb_build.cpu_below_x86_64_v3() is False
        assert x86_64_linux.calls == []

    def test_a_glibc_without_hwcaps_levels_is_not_judged(self, x86_64_linux) -> None:
        # glibc before 2.33 (Ubuntu 20.04, for one) prints no level list.
        x86_64_linux.output["stdout"] = "Usage: ld.so [OPTION]... EXECUTABLE-FILE\n"

        assert duckdb_build.cpu_below_x86_64_v3() is False


class TestLoadedBuild:
    def test_recognizes_the_baseline_install_root(self, monkeypatch, tmp_path) -> None:
        origin = _install(tmp_path / "baseline", marker=True)
        monkeypatch.setattr(
            duckdb_build, "find_spec", lambda _: SimpleNamespace(origin=str(origin))
        )

        assert duckdb_build.baseline_build_loaded() is True

    def test_the_venvs_wheel_is_not_the_baseline(self, monkeypatch, tmp_path) -> None:
        origin = _install(tmp_path / "site-packages", marker=False)
        monkeypatch.setattr(
            duckdb_build, "find_spec", lambda _: SimpleNamespace(origin=str(origin))
        )

        assert duckdb_build.baseline_build_loaded() is False

    def test_no_duckdb_is_not_the_baseline(self, monkeypatch) -> None:
        monkeypatch.setattr(duckdb_build, "find_spec", lambda _: None)

        assert duckdb_build.baseline_build_loaded() is False

    @pytest.mark.parametrize(
        ("output", "baseline", "runs"),
        [
            (CURRENT_CPU, False, True),
            (CURRENT_CPU, True, True),
            (SANDY_BRIDGE, True, True),
            (SANDY_BRIDGE, False, False),
        ],
        ids=["current-pypi", "current-baseline", "old-baseline", "old-pypi"],
    )
    def test_runs_here_only_when_the_cpu_can_execute_it(
        self, x86_64_linux, monkeypatch, output, baseline, runs
    ) -> None:
        x86_64_linux.output["stdout"] = output
        monkeypatch.setattr(duckdb_build, "baseline_build_loaded", lambda: baseline)

        assert duckdb_build.duckdb_runs_here() is runs


class TestBaselineSearchPath:
    def test_an_older_cpu_gets_the_installed_baseline(
        self, x86_64_linux, monkeypatch, tmp_path
    ) -> None:
        x86_64_linux.output["stdout"] = SANDY_BRIDGE
        root = tmp_path / "baseline"
        _install(root, marker=True)
        monkeypatch.setattr(duckdb_build, "BASELINE_ROOT", root)

        assert duckdb_build.baseline_search_path() == root

    def test_a_current_cpu_keeps_the_venvs_wheel(
        self, x86_64_linux, monkeypatch, tmp_path
    ) -> None:
        root = tmp_path / "baseline"
        _install(root, marker=True)
        monkeypatch.setattr(duckdb_build, "BASELINE_ROOT", root)

        assert duckdb_build.baseline_search_path() is None

    def test_an_image_without_the_build_selects_nothing(
        self, x86_64_linux, monkeypatch, tmp_path
    ) -> None:
        x86_64_linux.output["stdout"] = SANDY_BRIDGE
        monkeypatch.setattr(duckdb_build, "BASELINE_ROOT", tmp_path / "missing")

        assert duckdb_build.baseline_search_path() is None
