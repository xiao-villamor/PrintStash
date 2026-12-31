"""The amd64 image carries a DuckDB build every x86-64 CPU can execute.

DuckDB 2.x publishes its x86-64 wheels for x86-64-v3 only
(duckdb/duckdb#24391), and importing one on an older CPU kills the unified
process with SIGILL (issue #769). The Dockerfile builds the locked release
again without -march flags, the entrypoint selects it through
``app.modules.analytics.duckdb_build``, and the image refuses to build unless
that build runs on an emulated baseline CPU. These checks keep the three in
step; the build itself proves the binary.
"""

from __future__ import annotations

import re

from app.modules.analytics import duckdb_build
from tests.paths import BACKEND_DIR


def _dockerfile() -> str:
    return (BACKEND_DIR / "Dockerfile").read_text()


def _stage(name: str) -> str:
    match = re.search(
        rf"^FROM \S+ AS {name}\n(.*?)(?=^FROM |\Z)", _dockerfile(), re.M | re.S
    )
    assert match is not None, f"Dockerfile has no {name} stage"
    return match.group(1)


class TestDuckDBBaselineImage:
    def test_builds_the_locked_sdist_without_march_flags(self) -> None:
        stage = _stage("duckdb-baseline")

        assert "--no-binary duckdb" in stage
        assert "--require-hashes" in stage
        assert "duckdb:cmake.define.DUCKDB_OPTIMIZATION_PROFILE=NONE" in stage
        assert "COPY --from=duckdb-requirement /duckdb.txt" in stage

    def test_takes_the_requirement_from_the_lockfile(self) -> None:
        stage = _stage("duckdb-requirement")

        assert "uv export --frozen" in stage
        assert "--extra analytics" in stage

    def test_installs_where_the_selector_looks(self) -> None:
        stage = _stage("duckdb-baseline")
        root = str(duckdb_build.BASELINE_ROOT)

        assert f"--target {root}" in stage
        assert f"touch {root}/{duckdb_build.BASELINE_MARKER}" in stage

    def test_builds_only_for_amd64(self) -> None:
        assert 'if [ "$TARGETARCH" = amd64 ]' in _stage("duckdb-baseline")

    def test_runs_the_build_on_an_emulated_baseline_cpu(self) -> None:
        stage = _stage("duckdb-baseline")

        assert "qemu-x86_64 -cpu qemu64 /lib64/ld-linux-x86-64.so.2 --help" in stage
        assert "from duckdb_build import supported_hwcaps" in stage
        assert (
            f"PYTHONPATH={duckdb_build.BASELINE_ROOT} qemu-x86_64 -cpu qemu64" in stage
        )

    def test_ships_the_build_beside_the_venvs_wheel(self) -> None:
        stage = _stage("runtime")

        assert "COPY --from=duckdb-baseline /opt/duckdb /opt/duckdb" in stage
        assert "differs from the venv's" in stage

    def test_every_stage_uses_the_same_uv(self) -> None:
        pins = set(re.findall(r"COPY --from=(ghcr.io/astral-sh/uv:\S+)", _dockerfile()))

        assert len(pins) == 1, pins

    def test_the_entrypoint_asks_the_selector(self) -> None:
        entrypoint = (BACKEND_DIR / "docker-entrypoint.sh").read_text()

        assert "-m app.modules.analytics.duckdb_build" in entrypoint
