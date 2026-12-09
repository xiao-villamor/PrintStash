"""Choose the DuckDB build this CPU can execute.

DuckDB 2.0 compiles its PyPI wheels for x86-64-v3 (duckdb/duckdb#24391), so the
x86-64 wheel needs AVX2, BMI2 and FMA throughout, with no runtime dispatch. On
an older CPU the first such instruction raises SIGILL and kills the whole
unified process, including every Job (issue #769). The amd64 image therefore
also carries a baseline build of the same locked release, compiled with
``DUCKDB_OPTIMIZATION_PROFILE=NONE`` in the Dockerfile's ``duckdb-baseline``
stage. The entrypoint runs this module to put that build ahead of the venv's on
``PYTHONPATH`` when the CPU is older; analytics refuses to start when the
importable build still cannot run here.

glibc's dynamic loader is the authority for the CPU level: it reports which
``glibc-hwcaps`` levels the CPU *and* the kernel support (AVX needs OS XSAVE
support as well as the CPUID bit), using the psABI's own definition of each
level.
"""

import platform
import subprocess
import sys
from functools import cache
from importlib.util import find_spec
from pathlib import Path

# The Dockerfile's duckdb-baseline stage installs here and writes the marker.
BASELINE_ROOT = Path("/opt/duckdb/baseline")
BASELINE_MARKER = "PRINTSTASH_DUCKDB_BASELINE"

_X86_64_LOADER = Path("/lib64/ld-linux-x86-64.so.2")
_HWCAPS_HEADING = "Subdirectories of glibc-hwcaps directories"


def supported_hwcaps(loader_help: str) -> frozenset[str]:
    """Return the glibc-hwcaps levels ``ld.so --help`` marks as supported."""
    _, heading, levels = loader_help.partition(_HWCAPS_HEADING)
    if not heading:
        raise ValueError("The dynamic loader does not list glibc-hwcaps levels")
    supported: set[str] = set()
    for line in levels.splitlines()[1:]:
        if not line.startswith((" ", "\t")):
            break
        name, _, status = line.strip().partition(" ")
        if "supported" in status:
            supported.add(name)
    return frozenset(supported)


@cache
def cpu_below_x86_64_v3() -> bool:
    """Whether glibc reports that this x86-64 CPU cannot run x86-64-v3 code.

    Other architectures have no DuckDB wheel that needs the level. A host
    without glibc's x86-64 loader, or with a glibc older than 2.33 that does
    not report levels, cannot be judged; analytics keeps its former behavior.
    """
    if sys.platform != "linux" or platform.machine() != "x86_64":
        return False
    if not _X86_64_LOADER.is_file():
        return False
    result = subprocess.run(
        [str(_X86_64_LOADER), "--help"],
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    )
    if _HWCAPS_HEADING not in result.stdout:
        return False
    return "x86-64-v3" not in supported_hwcaps(result.stdout)


def baseline_build_loaded() -> bool:
    """Whether ``import duckdb`` resolves to a baseline build's install root."""
    spec = find_spec("duckdb")
    if spec is None or spec.origin is None:
        return False
    return (Path(spec.origin).parent.parent / BASELINE_MARKER).is_file()


def duckdb_runs_here() -> bool:
    return not cpu_below_x86_64_v3() or baseline_build_loaded()


def baseline_search_path() -> Path | None:
    """The directory to prepend to ``PYTHONPATH``, or None to keep the venv's."""
    if not cpu_below_x86_64_v3():
        return None
    if not (BASELINE_ROOT / BASELINE_MARKER).is_file():
        return None
    return BASELINE_ROOT


if __name__ == "__main__":
    path = baseline_search_path()
    if path is not None:
        print(path)
