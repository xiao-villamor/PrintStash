ARG PRINTSTASH_VARIANT=full
# The SQLite release the image builds and verifies (sqlite-builder, base).
ARG SQLITE_VERSION=3.54.1
ARG RUSTIC_VERSION=0.12.1

FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS python-builder
FROM rust:1.100-slim-bookworm@sha256:47145dcd375f5f2a29b245a79009b5a341c6001cf42e9bff5f5e5ab9f4abf16a AS rust-builder

FROM rust-builder AS opendal-builder

ARG OPENDAL_SOURCE_VERSION=0.60.0
ARG OPENDAL_SOURCE_SHA256=c03901e1b95c40932f59aed39b7c1bfb4b35bfc2e4b9d454d78c4961d1221b0c
ARG OPENDAL_SERVICES=services-memory,services-s3,services-webdav,services-gdrive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    python3 \
    python3-venv \
 && rm -rf /var/lib/apt/lists/*

# SFTP uses AsyncSSH; native amd64/arm64 image recovery proves this path.
# Build the exact OpenDAL release with only the registered service features,
# independently of the features selected in upstream wheels.
RUN curl -fsSL \
      "https://github.com/apache/opendal/archive/refs/tags/v${OPENDAL_SOURCE_VERSION}.tar.gz" \
      -o /tmp/opendal.tar.gz \
 && echo "${OPENDAL_SOURCE_SHA256}  /tmp/opendal.tar.gz" | sha256sum -c - \
 && mkdir -p /src /wheels \
 && tar -xzf /tmp/opendal.tar.gz -C /src --strip-components=1 \
 && python3 -m venv /tmp/maturin \
 && /tmp/maturin/bin/pip install --no-cache-dir 'maturin==1.9.6' \
 && cd /src/bindings/python \
 && /tmp/maturin/bin/maturin build --release --no-default-features \
      --features "pyo3/extension-module,abi3,${OPENDAL_SERVICES}" \
      --out /wheels \
 && rm -rf /src /tmp/opendal.tar.gz /tmp/maturin /usr/local/cargo/registry

FROM scratch AS opendal-wheel
COPY --from=opendal-builder /wheels /

FROM rust-builder AS native-builder

# Optional CPU render kernels (backend/rust) as a PyO3 abi3 module for CPython
# 3.11+. The application renders identical bytes with NumPy when the module is
# absent or incompatible, so the module is an accelerator, never a dependency.
# The meshoptimizer crate compiles its vendored C++ library, hence g++.
RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ python3 \
 && rm -rf /var/lib/apt/lists/*
# The canonical 3MF writer is a path dependency of the module's `python` feature.
COPY packages/printstash-3mf /src/packages/printstash-3mf
COPY rust /src/rust
RUN cd /src/rust \
 && PYO3_PYTHON=python3 cargo build --locked --release --features python --lib \
 && install -D -m 0644 target/release/libprintstash_native.so /out/printstash_native.abi3.so \
 && rm -rf target /usr/local/cargo/registry

# Debian trixie ships SQLite 3.46.1, which has the WAL-reset corruption race
# fixed in 3.51.3 (https://sqlite.org/wal.html#walresetbug). Build the pinned
# release with Debian's compile options; the base stage installs it ahead of
# the system library and fails unless Python loads exactly this version.
# tests/repo/test_sqlite_image.py keeps the pins and checks in step.
FROM python-builder AS sqlite-builder
ARG SQLITE_VERSION
ARG SQLITE_RELEASE_YEAR=2026
ARG SQLITE_SOURCE_SHA256=926ef8d3eab93fbf6e06011901273eec076b25594a4e1cdadd50c987f4f6d64e

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/*

RUN set -eu \
 && number="$(echo "$SQLITE_VERSION" | awk -F. '{ printf "%d%02d%02d00", $1, $2, $3 }')" \
 && curl -fsSL "https://www.sqlite.org/${SQLITE_RELEASE_YEAR}/sqlite-autoconf-${number}.tar.gz" \
      -o /tmp/sqlite.tar.gz \
 && echo "${SQLITE_SOURCE_SHA256}  /tmp/sqlite.tar.gz" | sha256sum -c - \
 && mkdir -p /src \
 && tar -xzf /tmp/sqlite.tar.gz -C /src --strip-components=1 \
 && cd /src \
 && CFLAGS="-O2 -fno-strict-aliasing \
      -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_ENABLE_DBPAGE_VTAB \
      -DSQLITE_ENABLE_DBSTAT_VTAB -DSQLITE_ENABLE_FTS3 \
      -DSQLITE_ENABLE_FTS3_PARENTHESIS -DSQLITE_ENABLE_FTS3_TOKENIZER \
      -DSQLITE_ENABLE_FTS4 -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_LOAD_EXTENSION \
      -DSQLITE_ENABLE_MATH_FUNCTIONS \
      -DSQLITE_ENABLE_PREUPDATE_HOOK -DSQLITE_ENABLE_RTREE -DSQLITE_ENABLE_SESSION \
      -DSQLITE_ENABLE_STMTVTAB -DSQLITE_ENABLE_UNLOCK_NOTIFY \
      -DSQLITE_ENABLE_UPDATE_DELETE_LIMIT \
      -DSQLITE_SECURE_DELETE -DSQLITE_SOUNDEX -DSQLITE_LIKE_DOESNT_MATCH_BLOBS \
      -DSQLITE_MAX_DEFAULT_PAGE_SIZE=32768 -DSQLITE_MAX_SCHEMA_RETRY=25 \
      -DSQLITE_MAX_VARIABLE_NUMBER=250000 \
      -DSQLITE_USE_URI=1 -DSQLITE_ALLOW_ROWID_IN_VIEW" \
    ./configure --prefix=/opt/sqlite --disable-static --enable-load-extension \
 && make -j"$(nproc)" \
 && make install \
 && LD_LIBRARY_PATH=/opt/sqlite/lib python3 -c "import sqlite3, sys; \
options = {row[0] for row in sqlite3.connect(':memory:').execute('PRAGMA compile_options')}; \
required = {'ENABLE_FTS5', 'ENABLE_FTS4', 'ENABLE_RTREE', 'ENABLE_LOAD_EXTENSION', \
'ENABLE_MATH_FUNCTIONS', 'ENABLE_COLUMN_METADATA', 'ENABLE_DBSTAT_VTAB', \
'ENABLE_UPDATE_DELETE_LIMIT', 'SECURE_DELETE', \
'LIKE_DOESNT_MATCH_BLOBS', 'MAX_VARIABLE_NUMBER=250000', 'MAX_SCHEMA_RETRY=25', \
'MAX_DEFAULT_PAGE_SIZE=32768', \
'THREADSAFE=1'}; \
missing = required - options; \
db = sqlite3.connect('/tmp/defaults.db'); \
defaults = {name: db.execute(f'PRAGMA {name}').fetchone()[0] for name in \
('recursive_triggers', 'secure_delete', 'auto_vacuum', 'synchronous', 'cache_size', \
'temp_store', 'page_size', 'journal_size_limit', 'trusted_schema')}; \
debian = {'recursive_triggers': 0, 'secure_delete': 1, 'auto_vacuum': 0, 'synchronous': 2, \
'cache_size': -2000, 'temp_store': 0, 'page_size': 4096, 'journal_size_limit': -1, \
'trusted_schema': 1}; \
assert sqlite3.sqlite_version == sys.argv[1], sqlite3.sqlite_version; \
assert not missing, sorted(missing); \
assert defaults == debian, defaults" "$SQLITE_VERSION" \
 && rm -rf /src /tmp/sqlite.tar.gz /tmp/defaults.db /opt/sqlite/bin /opt/sqlite/share \
      /opt/sqlite/lib/pkgconfig /opt/sqlite/include

FROM python-builder AS bgcode-builder
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git cmake g++ make libboost-dev libboost-nowide-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
COPY scripts/build-bgcode.sh /tmp/build-bgcode.sh
RUN sh /tmp/build-bgcode.sh

FROM scratch AS bgcode-binary
COPY --from=bgcode-builder /opt/libbgcode/bin/bgcode /bgcode

FROM python-builder AS rustic-builder
ARG RUSTIC_VERSION
ARG RUSTIC_AMD64_SHA256=b1b9adaa4f41b4ebf52d4e1309e1715495bf5759afe6740d203dadbd400ee346
ARG RUSTIC_ARM64_SHA256=4bf9b5286ca9c43b8659e29fac864f63890ef04326b0e0ae4b0674e4fa466784
ARG RUSTIC_LICENSE_MIT_SHA256=18c5d5d24502c109cd5f1399a71f5513465020092255a6489f87853e4c6820fb
ARG RUSTIC_LICENSE_APACHE_SHA256=cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30
ARG TARGETARCH

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) machine=x86_64; digest="$RUSTIC_AMD64_SHA256" ;; \
      arm64) machine=aarch64; digest="$RUSTIC_ARM64_SHA256" ;; \
      *) echo "Rustic has no pinned release for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    source="https://raw.githubusercontent.com/rustic-rs/rustic/v${RUSTIC_VERSION}"; \
    licenses=/opt/rustic/share/licenses/rustic; \
    mkdir -p /opt/rustic/bin "$licenses"; \
    curl -fsSL \
      "https://github.com/rustic-rs/rustic/releases/download/v${RUSTIC_VERSION}/rustic-v${RUSTIC_VERSION}-${machine}-unknown-linux-musl.tar.gz" \
      -o /tmp/rustic.tar.gz; \
    curl -fsSL "$source/LICENSE-MIT" -o "$licenses/LICENSE-MIT"; \
    curl -fsSL "$source/LICENSE-APACHE" -o "$licenses/LICENSE-APACHE"; \
    printf '%s  %s\n' \
      "$digest" /tmp/rustic.tar.gz \
      "$RUSTIC_LICENSE_MIT_SHA256" "$licenses/LICENSE-MIT" \
      "$RUSTIC_LICENSE_APACHE_SHA256" "$licenses/LICENSE-APACHE" \
      | sha256sum -c -; \
    tar -xzf /tmp/rustic.tar.gz -C /opt/rustic/bin --no-same-owner rustic; \
    chmod 0755 /opt/rustic/bin/rustic; \
    chmod 0644 "$licenses/LICENSE-MIT" "$licenses/LICENSE-APACHE"; \
    rm /tmp/rustic.tar.gz

# DuckDB 2.x publishes its x86-64 wheels for x86-64-v3 only (duckdb/duckdb#24391):
# AVX2, BMI2 and FMA run without runtime dispatch, so an older CPU dies with
# SIGILL on first use (issue #769). The amd64 image also carries the same locked
# release built for any x86-64 CPU; the entrypoint selects it on an older CPU
# (app/modules/analytics/duckdb_build.py). tests/repo/test_duckdb_image.py keeps
# the stage, the selector and the entrypoint in step.
#
# Only the DuckDB requirement, with every locked hash, reaches the build stage,
# so an unrelated dependency change does not rebuild DuckDB.
FROM python-builder AS duckdb-requirement
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv
WORKDIR /src
COPY --chmod=0644 pyproject.toml uv.lock ./
COPY --chmod=0644 packages/printstash-core/pyproject.toml ./packages/printstash-core/pyproject.toml
RUN uv export --frozen --no-dev --extra analytics --no-emit-project --no-emit-workspace \
      --no-annotate --no-header --format requirements-txt \
    | awk '/^duckdb==/ { keep = 1; print; next } keep && /^ / { print; next } { keep = 0 }' \
      > /duckdb.txt \
 && grep -q '^duckdb==' /duckdb.txt

FROM python-builder AS duckdb-baseline
ARG TARGETARCH
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv
COPY --from=duckdb-requirement /duckdb.txt /tmp/duckdb.txt
# The sdist's hash comes from uv.lock. DUCKDB_OPTIMIZATION_PROFILE=NONE drops
# every -march flag, so the build runs on any x86-64 CPU, including virtual
# CPUs below x86-64-v2. arm64 wheels already target plain armv8-a.
RUN mkdir -p /opt/duckdb/baseline \
 && if [ "$TARGETARCH" = amd64 ]; then \
      apt-get update \
      && apt-get install -y --no-install-recommends g++ make qemu-user \
      && rm -rf /var/lib/apt/lists/* \
      && UV_CACHE_DIR=/tmp/uv-cache uv pip install --python /usr/local/bin/python3 \
           --target /opt/duckdb/baseline --no-deps --require-hashes --no-binary duckdb \
           --config-settings-package 'duckdb:cmake.define.DUCKDB_OPTIMIZATION_PROFILE=NONE' \
           -r /tmp/duckdb.txt \
      && rm -rf /tmp/uv-cache \
      && touch /opt/duckdb/baseline/PRINTSTASH_DUCKDB_BASELINE; \
    fi
# Prove on an emulated baseline CPU (QEMU's qemu64 has no SSSE3, SSE4, AVX or
# BMI) that glibc reports it below x86-64-v3 in the format the selector parses,
# and that this build imports and runs the locked release there. QEMU does not
# follow exec, so the loader runs under it directly.
COPY --chmod=0644 app/modules/analytics/duckdb_build.py /tmp/duckdb_build.py
RUN if [ "$TARGETARCH" = amd64 ]; then \
      qemu-x86_64 -cpu qemu64 /lib64/ld-linux-x86-64.so.2 --help \
        | /usr/local/bin/python3 -I -c "import sys; sys.path.insert(0, '/tmp'); \
from duckdb_build import supported_hwcaps; \
levels = supported_hwcaps(sys.stdin.read()); \
assert 'x86-64-v3' not in levels, levels" \
      && locked="$(sed -n 's/^duckdb==\([^ ]*\).*/\1/p' /tmp/duckdb.txt)" \
      && PYTHONPATH=/opt/duckdb/baseline qemu-x86_64 -cpu qemu64 /usr/local/bin/python3 -c "import duckdb, sys; \
assert duckdb.__file__.startswith('/opt/duckdb/baseline/'), duckdb.__file__; \
assert duckdb.__version__ == sys.argv[1], duckdb.__version__; \
assert duckdb.sql('SELECT sum(i) FROM range(1000) t(i)').fetchall() == [(499500,)]" "$locked"; \
    fi \
 && rm -f /tmp/duckdb_build.py /opt/duckdb/baseline/.lock

FROM scratch AS compiled
COPY --from=opendal-builder /wheels /opendal
COPY --from=native-builder /out /native
COPY --from=sqlite-builder /opt/sqlite /sqlite
COPY --from=bgcode-builder /opt/libbgcode /bgcode
COPY --from=rustic-builder /opt/rustic /rustic
COPY --from=duckdb-baseline /opt/duckdb /duckdb

FROM python:3.14.10-slim-trixie AS base
ARG SQLITE_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_CACHE_DIR=/tmp/.uv_cache \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    curl \
    libstdc++6 zlib1g \
    # bsdtar decompresses RAR members for rarfile; stored members need no tool.
    libarchive-tools \
    fonts-wqy-microhei \
 && rm -rf /var/lib/apt/lists/*

# ldconfig reads /etc/ld.so.conf.d alphabetically, and aarch64-linux-gnu.conf
# sorts before libc.conf (/usr/local/lib). A directory registered by a file that
# sorts first precedes Debian's libsqlite3 on every architecture.
COPY --from=sqlite-builder /opt/sqlite/lib/ /opt/sqlite/lib/
RUN echo /opt/sqlite/lib > /etc/ld.so.conf.d/00-printstash-sqlite.conf \
 && ldconfig \
 && SQLITE_VERSION="$SQLITE_VERSION" python3 -c "import os, sqlite3; \
assert sqlite3.sqlite_version == os.environ['SQLITE_VERSION'], sqlite3.sqlite_version"

COPY --from=bgcode-builder /opt/libbgcode/bin/bgcode /usr/local/bin/bgcode
COPY --from=bgcode-builder /opt/libbgcode/share/licenses/libbgcode /usr/local/share/licenses/libbgcode

COPY --chmod=0644 pyproject.toml uv.lock ./
COPY --chmod=0644 packages/printstash-core/pyproject.toml ./packages/printstash-core/pyproject.toml

FROM base AS dependencies-common
# The heavy transitive dependencies depend on lockfiles, not application source.
RUN uv sync --frozen --no-dev --no-editable --extra analytics --no-install-workspace

FROM dependencies-common AS dependencies-lite
COPY --chmod=0644 packages/printstash-core/src ./packages/printstash-core/src
RUN uv sync --frozen --no-dev --no-editable --extra analytics \
 && uv cache clean \
 && rm -rf "$UV_CACHE_DIR"

FROM dependencies-common AS dependencies-full
ARG OPENDAL_PYTHON_VERSION=0.48.0
COPY --from=opendal-builder /wheels /tmp/opendal-wheels
# One image serves every host. The GPU runtime (wgpu, ONNX Runtime's WebGPU
# provider and the Vulkan/Mesa userspace) is always installed and does nothing
# until a device is handed to the container: with no device, discovery finds
# only a software adapter and every operation stays on the CPU. Handing a device
# in is a runtime choice (see docs/compute.md), never a different image.
# OpenCASCADE's Python binding links libGL.so.1 even without VTK; without
# libgl1 every STEP B-rep read (volume, similarity fingerprint) is unavailable.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-client libvulkan1 mesa-vulkan-drivers libegl1 libgl1 libgl1-mesa-dri libglx-mesa0 \
 && rm -rf /var/lib/apt/lists/* \
 && uv sync --frozen --no-dev --no-editable --extra analytics --extra full --extra gpu --no-install-workspace
COPY --from=rustic-builder /opt/rustic/bin/rustic /usr/local/bin/rustic
COPY --from=rustic-builder /opt/rustic/share/licenses/rustic /usr/local/share/licenses/rustic
COPY --chmod=0644 packages/printstash-core/src ./packages/printstash-core/src
RUN uv sync --frozen --no-dev --no-editable --extra analytics --extra full --extra gpu \
 && uv pip install --reinstall "/tmp/opendal-wheels/opendal-${OPENDAL_PYTHON_VERSION}-"*.whl \
 && .venv/bin/python -c 'import opendal, asyncssh, wgpu, onnxruntime, OCP.BRep, OCP.STEPControl' \
 && rm -rf /tmp/opendal-wheels \
 && uv cache clean \
 && rm -rf "$UV_CACHE_DIR"

FROM dependencies-${PRINTSTASH_VARIANT} AS runtime
ARG PRINTSTASH_VARIANT
ARG RUSTIC_VERSION
ARG PRINTSTASH_DBOS_NOTIFICATIONS=true

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin printstash \
 && mkdir -p /data/files /data/thumbs /data/staging /data/backups /data/db \
 && chown -R printstash:printstash /data

# Keep any legacy/operator-supplied uv command away from the root-owned
# build cache. The shipped entrypoint and CMD execute the virtualenv directly,
# but older Compose overrides must still be able to start as printstash.
ENV UV_CACHE_DIR=/tmp/printstash-uv-cache \
    UV_NO_SYNC=1

COPY --chown=printstash:printstash app ./app
COPY scripts/experimental_dbos_notifications.py ./scripts/experimental_dbos_notifications.py
RUN case "$PRINTSTASH_DBOS_NOTIFICATIONS" in \
      true) .venv/bin/python scripts/experimental_dbos_notifications.py \
        "$(.venv/bin/python -c 'import importlib.util; print(next(iter(importlib.util.find_spec("dbos").submodule_search_locations)))')" ;; \
      false) ;; \
      *) echo "PRINTSTASH_DBOS_NOTIFICATIONS must be true or false" >&2; exit 1 ;; \
    esac
# The image turns notifications on exactly when it carries the verified patch;
# source installs keep the unpatched SDK and the setting's default of false.
ENV VAULT_JOBS_SQLITE_QUEUE_NOTIFICATIONS=${PRINTSTASH_DBOS_NOTIFICATIONS}
# Fresh guarded parsers share code bytes, never interpreter or parser state.
# Runtime bytecode writes are disabled, so compile application sources at build.
RUN .venv/bin/python -m compileall -q app
# The baseline DuckDB build is empty on arm64; on amd64 it must be the venv's
# locked release, so either build answers the same queries.
COPY --from=duckdb-baseline /opt/duckdb /opt/duckdb
RUN if [ -f /opt/duckdb/baseline/PRINTSTASH_DUCKDB_BASELINE ]; then \
      venv="$(.venv/bin/python -c 'import duckdb; print(duckdb.__version__)')" \
      && baseline="$(PYTHONPATH=/opt/duckdb/baseline .venv/bin/python -c 'import duckdb; print(duckdb.__version__)')" \
      && [ "$venv" = "$baseline" ] || { echo "DuckDB baseline $baseline differs from the venv's $venv" >&2; exit 1; }; \
    fi
# Install the native module and prove this image loads and verifies its render
# kernels and loads its canonical 3MF writer.
COPY --from=native-builder /out/printstash_native.abi3.so /tmp/printstash_native.abi3.so
RUN install -m 0644 /tmp/printstash_native.abi3.so \
      "$(.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["platlib"])')/" \
 && rm /tmp/printstash_native.abi3.so \
 && .venv/bin/python -m app.modules.media.native_render --require \
 && .venv/bin/python -m app.modules.media.canonical_3mf --require \
 && .venv/bin/python -m app.modules.media.project_conversion --require
# The full image must construct every registered OpenDAL service from its
# compiled wheel; the registry, not this file, names those services.
RUN case "$PRINTSTASH_VARIANT" in \
      full) .venv/bin/python -m app.modules.storage.transports.compiled ;; \
      lite) ;; \
      *) echo "PRINTSTASH_VARIANT must be full or lite" >&2; exit 1 ;; \
    esac
COPY --chown=printstash:printstash --chmod=0644 alembic.ini ./alembic.ini
COPY --chown=printstash:printstash alembic ./alembic
COPY docker-entrypoint.sh ./docker-entrypoint.sh
# The entrypoint re-execs as the unprivileged runtime user, which needs read as
# well as execute permission regardless of the build context's local umask.
RUN chmod 0755 ./docker-entrypoint.sh

# Mount one volume here. Every app-owned path (database, files, thumbnails,
# staging, backups, caches) is a child, and staging must share that mount for
# imports to publish by hard link instead of copying.
ENV VAULT_DATA_ROOT=/data \
    VAULT_ANALYTICS_URL=duckdb:///analytics/prints.duckdb \
    PUID=10001 \
    PGID=10001 \
    PRINTSTASH_IMAGE_VARIANT=${PRINTSTASH_VARIANT}

RUN case "$PRINTSTASH_VARIANT" in \
      full) \
        installed="$(setpriv --reuid=printstash --regid=printstash --clear-groups rustic --version)" \
        && [ "${installed##*[ v]}" = "$RUSTIC_VERSION" ] \
        || { echo "Rustic $RUSTIC_VERSION does not run as printstash: $installed" >&2; exit 1; } ;; \
      lite) \
        if command -v rustic; then echo "The lite image must not carry Rustic" >&2; exit 1; fi ;; \
    esac

EXPOSE 8000

# Entrypoint runs DB migrations, then execs CMD. Migrations therefore run on
# every container start regardless of the orchestrator's command (issue #29).
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers"]
