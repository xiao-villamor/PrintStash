"""The image runs a pinned SQLite release that has the WAL-reset fix.

Debian trixie's system library (3.46.1) predates SQLite 3.51.3, which fixed a
corruption race between concurrent WAL writers and checkpoints
(https://sqlite.org/wal.html#walresetbug). PrintStash runs WAL with pooled
request, Job and reconciler connections, the configuration that race needs.
The image therefore builds an exact SQLite release from verified source, keeps
Debian's compile-time behaviour, and refuses to build when Python would load
any other library.
"""

from __future__ import annotations

import re

from tests.paths import BACKEND_DIR

# The first release with the WAL-reset fix.
WAL_RESET_FIXED = (3, 51, 3)
# Debian's options the application relies on: FTS5 Search, R*Tree, loadable
# sqlite-vec, the bound-parameter ceiling of batched reads, secure deletes and
# LIKE over BLOB columns, and Debian's ceiling for the automatic page size.
REQUIRED_OPTIONS = (
    "ENABLE_FTS5",
    "ENABLE_FTS4",
    "ENABLE_RTREE",
    "ENABLE_LOAD_EXTENSION",
    "ENABLE_MATH_FUNCTIONS",
    "ENABLE_COLUMN_METADATA",
    "ENABLE_DBSTAT_VTAB",
    "ENABLE_UPDATE_DELETE_LIMIT",
    "SECURE_DELETE",
    "LIKE_DOESNT_MATCH_BLOBS",
    "MAX_VARIABLE_NUMBER=250000",
    "MAX_SCHEMA_RETRY=25",
    "MAX_DEFAULT_PAGE_SIZE=32768",
    "THREADSAFE=1",
)


def _dockerfile() -> str:
    return (BACKEND_DIR / "Dockerfile").read_text()


def _arg(name: str) -> str:
    match = re.search(rf"^ARG {name}=(\S+)$", _dockerfile(), re.M)
    assert match is not None, f"Dockerfile does not declare ARG {name}"
    return match.group(1)


def _stage(name: str) -> str:
    match = re.search(
        rf"^FROM \S+ AS {name}\n(.*?)(?=^FROM |\Z)", _dockerfile(), re.M | re.S
    )
    assert match is not None, f"Dockerfile has no {name} stage"
    return match.group(1)


class TestSQLiteImage:
    def test_pins_a_release_with_the_wal_reset_fix(self) -> None:
        version = tuple(int(part) for part in _arg("SQLITE_VERSION").split("."))

        assert len(version) == 3
        assert version >= WAL_RESET_FIXED

    def test_verifies_the_source_archive(self) -> None:
        builder = _stage("sqlite-builder")

        assert re.fullmatch(r"[0-9a-f]{64}", _arg("SQLITE_SOURCE_SHA256"))
        assert "sha256sum -c -" in builder
        assert "https://www.sqlite.org/${SQLITE_RELEASE_YEAR}/" in builder

    def test_keeps_debians_compile_time_behaviour(self) -> None:
        builder = _stage("sqlite-builder")

        for option in REQUIRED_OPTIONS:
            assert f"'{option}'" in builder, f"build does not verify {option}"

    def test_keeps_debians_connection_defaults(self) -> None:
        # Debian lists DEFAULT_RECURSIVE_TRIGGERS yet defaults it off; library
        # revision triggers rely on that, so the build compares effective
        # defaults, not option names alone.
        builder = _stage("sqlite-builder")

        assert "-DSQLITE_DEFAULT_RECURSIVE_TRIGGERS" not in builder
        assert "'recursive_triggers': 0" in builder
        assert "'secure_delete': 1" in builder
        assert "assert defaults == debian" in builder

    def test_declares_the_version_once(self) -> None:
        assert len(re.findall(r"^ARG SQLITE_VERSION=", _dockerfile(), re.M)) == 1

    def test_python_loads_exactly_the_pinned_library(self) -> None:
        base = _stage("base")

        # ldconfig reads /etc/ld.so.conf.d alphabetically. /usr/local/lib
        # (libc.conf) precedes x86_64-linux-gnu.conf but follows
        # aarch64-linux-gnu.conf, so arm64 loaded Debian's 3.46.1. A directory
        # registered by a file that sorts first wins on every architecture.
        assert "COPY --from=sqlite-builder /opt/sqlite/lib/ /opt/sqlite/lib/" in base
        assert "/opt/sqlite/lib > /etc/ld.so.conf.d/00-printstash-sqlite.conf" in base
        assert "/usr/local/lib/libsqlite3" not in base
        assert "ldconfig" in base
        assert "sqlite3.sqlite_version == os.environ['SQLITE_VERSION']" in base, (
            "the base stage must fail when Python loads another SQLite"
        )

    def test_builder_targets_the_runtime_debian_release(self) -> None:
        images = {
            stage: image
            for image, stage in re.findall(
                r"^FROM (\S+) AS (\S+)$", _dockerfile(), re.M
            )
        }

        assert images["sqlite-builder"] == "python-builder"
        assert images["base"] == "python-builder"
        assert (
            images["python-builder"].partition("@")[0] == "python:3.14.10-slim-trixie"
        )
