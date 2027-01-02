"""The deployment files agreeing with each other about limits and exposure.

Nothing in this repo imports an nginx config or a compose file, so nothing else
notices when one drifts from the settings it is supposed to mirror. The failures
that follow are all of the same kind: the software is correct, the deployment is
not, and the symptom appears only on a real installation.

The upload limit is the clearest chain. A user's upload has to pass the backend's
own `body_limit`, nginx's `client_max_body_size`, and whatever the compose file
put in the frontend's environment — and the smallest of the three wins. If they
disagree, uploads fail at a size no setting in the UI explains, with a 413 from a
proxy the user does not know exists.

The rest are exposure. A default `docker compose up` must not publish the API
port or a database port on the host: a self-hoster who assumed the frontend was
the only door would have put PrintStash's database on their LAN. And both runtime
images must drop to an unprivileged user, because a container that runs as root
turns any RCE into host access. These are one-line mistakes to make in a
Dockerfile and invisible until somebody scans the host.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.modules.printing.command_deadline import COMMAND_DEADLINE_S
from tests.paths import FIXTURES_DIR, REPO_ROOT

# The regex location that lets mesh payloads out of the uncompressed JSON API.
MESH_PATHS = (
    r"^/api/v1/(files/\d+|share/[^/]+/files/\d+"
    r"|shared-collections/[^/]+/files/[^/]+)/(stl|viewer-mesh)$"
)
# The regex location of the JSON reads the proxy compresses.
COMPRESSED_READS = (
    r"^/api/v1/(models/(browse(/card-revisions|/selection)?|facets|\d+)|outliner/collections"
    r"|collections/children|tags)$"
)
# Raising this list is the review this file exists to force: each entry was
# checked to name no secret and to set no validator a later write must match.
ASSESSED_COMPRESSED_READS = {
    "/api/v1/collections/children",
    "/api/v1/models/browse",
    "/api/v1/models/browse/card-revisions",
    "/api/v1/models/browse/selection",
    "/api/v1/models/facets",
    "/api/v1/models/{model_id}",
    "/api/v1/outliner/collections",
    "/api/v1/tags",
}
COMPRESSED_PRINTING_READS = (
    r"^/api/v1/(printers/\d+/jobs|fleet/(queue|summary)|outliner/entries)$"
)
ASSESSED_PRINTING_READS = {
    "/api/v1/fleet/queue",
    "/api/v1/fleet/summary",
    "/api/v1/outliner/entries",
    "/api/v1/printers/{printer_id}/jobs",
}
SLICER_PATHS = r"^/slicer/(printers/\d+/)?api/"
DESIGN_VERSION_LIST = r"^/api/v1/models/\d+/design-versions$"
ASSESSED_DESIGN_READS = {"/api/v1/models/{model_id}/design-versions"}
ASSESSED_READS = (
    ASSESSED_COMPRESSED_READS | ASSESSED_PRINTING_READS | ASSESSED_DESIGN_READS
)
COMPRESSED_LOCATIONS = [
    pytest.param(DESIGN_VERSION_LIST, ASSESSED_DESIGN_READS, id="design-versions"),
    pytest.param(COMPRESSED_READS, ASSESSED_COMPRESSED_READS, id="library"),
    pytest.param(COMPRESSED_PRINTING_READS, ASSESSED_PRINTING_READS, id="printing"),
]
SECRET_FIELD = re.compile(r"token|secret|password|credential|api_?key|private", re.I)


def _root() -> Path:
    return REPO_ROOT


class TestFrontendNginxConf:
    def test_frontend_nginx_uses_runtime_upload_limit_template(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        assert "client_max_body_size ${NGINX_CLIENT_MAX_BODY_SIZE};" in conf

    def test_archive_upload_streams_to_the_api_without_proxy_body_buffering(
        self,
    ) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        archive_location = conf.split("location = /api/v1/ingest/archive/inspect {", 1)[
            1
        ].split("}", 1)[0]

        assert "proxy_request_buffering off;" in archive_location
        assert "proxy_http_version 1.1;" in archive_location
        assert "proxy_pass http://api:8000;" in archive_location

    @pytest.mark.parametrize(
        ("path", "matches"),
        [
            ("/slicer/api/version", True),
            ("/slicer/api/files/local", True),
            ("/slicer/printers/7/api/files/local", True),
            ("/slicer", False),
            ("/slicer/printers/7", False),
            ("/slicer/printers/x/api/version", False),
            ("/other/slicer/api/version", False),
        ],
    )
    def test_slicer_requests_reach_the_api(self, path: str, matches: bool) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        development = (_root() / "frontend" / "vite.config.ts").read_text()
        pattern = SLICER_PATHS.replace("(", "(?:").replace("\\", "\\\\")

        assert f"location ~ {SLICER_PATHS} {{" in conf
        assert f'"{pattern}"' in development
        assert bool(re.match(SLICER_PATHS, path)) is matches

    def test_slicer_uploads_stream_to_the_api_like_other_uploads(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        def directives(location: str) -> list[str]:
            return conf.split(f"location {location} {{", 1)[1].split("}", 1)[0].split()

        slicer = directives(f"~ {SLICER_PATHS}")
        assert slicer == directives("= /api/v1/ingest/archive/inspect")
        assert "client_max_body_size" not in slicer

    def test_every_packaged_variant_serves_the_shared_proxy_template(self) -> None:
        unified = (_root() / "backend" / "unified" / "Dockerfile").read_text()
        frontend = (_root() / "frontend" / "Dockerfile").read_text()

        assert "nginx.conf /etc/nginx/templates/default.conf.template" in frontend
        assert (
            "/etc/nginx/templates/default.conf.template /app/nginx-server.template"
            in unified
        )

    def test_frontend_nginx_compresses_static_text_but_not_api_responses(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        assert "gzip on;" in conf
        assert "gzip_vary on;" in conf
        assert "application/javascript" in conf
        assert "text/css" in conf
        assert "font/woff2" not in conf
        api_location = conf.split("location /api/v1/ {", 1)[1].split("}", 1)[0]
        assert "gzip off;" in api_location

    @pytest.mark.parametrize(
        ("path", "matches"),
        [
            ("/api/v1/files/7/stl", True),
            ("/api/v1/files/7/viewer-mesh", True),
            ("/api/v1/share/token/files/7/stl", True),
            ("/api/v1/share/token/files/7/viewer-mesh", True),
            ("/api/v1/shared-collections/token/files/ref/stl", True),
            ("/api/v1/shared-collections/token/files/ref/viewer-mesh", True),
            ("/api/v1/shared-collections/token/files/ref/download", False),
            ("/api/v1/files/7/download", False),
            ("/api/v1/files/7/viewer-mesh/extra", False),
            ("/api/v1/models/7", False),
        ],
    )
    def test_viewer_mesh_location_names_only_mesh_payloads(
        self, path: str, matches: bool
    ) -> None:
        """Only mesh bytes leave the uncompressed API; JSON never matches."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        assert f"location ~ {MESH_PATHS} {{" in conf
        assert bool(re.match(MESH_PATHS, path)) is matches

    def test_viewer_meshes_are_compressed_at_the_proxy(self) -> None:
        """Mesh bytes still shrink under gzip; the JSON API stays uncompressed."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        mesh_location = conf.split(f"location ~ {MESH_PATHS} {{", 1)[1].split("}", 1)[0]

        assert "gzip on;" in mesh_location
        assert (
            "gzip_types application/sla application/vnd.printstash.viewer-mesh;"
            in mesh_location
        )
        assert "gzip_proxied any;" in mesh_location

    def test_viewer_meshes_stream_without_proxy_temp_files(self) -> None:
        """A slow client must not make nginx spool a large mesh to disk."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        mesh_location = conf.split(f"location ~ {MESH_PATHS} {{", 1)[1].split("}", 1)[0]

        assert "proxy_buffering off;" in mesh_location
        assert "proxy_pass http://api:8000;" in mesh_location
        assert (
            "proxy_set_header X-Forwarded-Proto $ps_forwarded_proto;" in mesh_location
        )

    def test_viewer_mesh_location_precedes_the_general_api_proxy(self) -> None:
        """Both are matched for a mesh path; the regex must be the one declared."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        assert conf.index(MESH_PATHS) < conf.index("location /api/v1/ {")

    @pytest.mark.parametrize(("pattern", "assessed"), COMPRESSED_LOCATIONS)
    def test_compressed_reads_are_exactly_the_assessed_routes(
        self, pattern: str, assessed: set[str]
    ) -> None:
        """Widening the pattern to an unassessed route fails here, not in review."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        spec = json.loads((FIXTURES_DIR / "openapi_contract.json").read_text())

        assert f"location ~ {pattern} {{" in conf
        assert {
            path
            for path in spec["paths"]
            if re.match(pattern, re.sub(r"\{[^}]+\}", "7", path))
        } == assessed

    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/jobs",
            "/api/v1/jobs/7",
            "/api/v1/admin/work",
            "/api/v1/admin/audit",
            "/api/v1/storage/providers",
            "/api/v1/printers",
            "/api/v1/printers/7",
            "/api/v1/printers/7/jobs/extra",
            "/api/v1/fleet/queue/7",
            "/api/v1/models/7/design-versions/",
            "/api/v1/models/7/design-versions/8",
            "/api/v1/models/7/design-versions/8/activate",
            "/api/v1/models/7/design-versions/preflight",
            "/api/v1/models/foo/design-versions",
            "/api/v1/share/token/models/7/design-versions",
        ],
    )
    def test_refused_reads_stay_uncompressed(self, path: str) -> None:
        """Refuse sensitive reads and unassessed neighbors of compressed routes."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        location = _api_location(conf, path)

        assert "gzip off;" in location
        assert "gzip on;" not in location

    @pytest.mark.parametrize("path", sorted(ASSESSED_READS))
    def test_compressed_reads_name_no_secret(self, path: str) -> None:
        """BREACH needs a secret in the compressed body; none of these has one."""
        spec = json.loads((FIXTURES_DIR / "openapi_contract.json").read_text())
        fields: set[str] = set()
        for operation in spec["paths"][path].values():
            for response in operation["responses"].values():
                for media in response.get("content", {}).values():
                    _collect_fields(spec, media.get("schema", {}), fields, set())

        assert fields, path
        assert sorted(f for f in fields if SECRET_FIELD.search(f)) == []

    @pytest.mark.parametrize(
        "path", sorted(ASSESSED_PRINTING_READS | ASSESSED_DESIGN_READS)
    )
    def test_printing_or_design_reads_carry_no_free_form_object(
        self, path: str
    ) -> None:
        """A field check cannot see what an undeclared object holds."""
        spec = json.loads((FIXTURES_DIR / "openapi_contract.json").read_text())
        reached = json.dumps(spec["paths"][path])
        schemas = spec["components"]["schemas"]
        pending, seen = [reached], set[str]()
        while pending:
            for name in re.findall(r"#/components/schemas/(\w+)", pending.pop()):
                if name not in seen and name != "HTTPValidationError":
                    seen.add(name)
                    pending.append(json.dumps(schemas[name]))

        assert seen
        assert [n for n in sorted(seen) if _has_free_form(schemas[n])] == []

    @pytest.mark.parametrize("path", sorted(ASSESSED_READS))
    def test_compressed_reads_compress_json_behind_another_proxy(
        self, path: str
    ) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        location = _api_location(conf, re.sub(r"\{[^}]+\}", "7", path))

        assert "gzip on;" in location
        assert "gzip_types application/json;" in location
        assert "gzip_proxied any;" in location
        assert "proxy_pass http://api:8000;" in location
        assert "proxy_set_header X-Forwarded-Proto $ps_forwarded_proto;" in location

    def test_design_version_list_restricts_gzip_to_get(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        location = _api_location(conf, "/api/v1/models/7/design-versions")

        assert "gzip off;" in location
        assert location.count("gzip on;") == 1
        assert re.search(r"if \(\$request_method = GET\) \{\s*gzip on;\s*\}", location)

    def test_design_version_list_preserves_api_proxy_settings(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        general = _api_location(conf, "/api/v1/jobs")

        location = _api_location(conf, "/api/v1/models/7/design-versions")

        assert "proxy_read_timeout 86400;" in location
        assert re.findall(r"proxy_\w+ [^;]+;", location) == re.findall(
            r"proxy_\w+ [^;]+;", general
        )

    def test_a_printer_command_answers_before_a_proxy_gives_up(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        guide = (_root() / "docs" / "provider-support.md").read_text()
        location = _api_location(conf, "/api/v1/printers/7/cancel")

        shipped = re.search(r"proxy_read_timeout (\d+);", location)
        advised = re.search(r"allow\s+at\s+least\s+(\d+)\s+seconds", guide)

        assert shipped is not None and advised is not None
        assert COMMAND_DEADLINE_S < min(int(shipped[1]), int(advised[1]))

    def test_keeps_browser_engine_modules_behind_the_authenticated_proxy(self) -> None:
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        block = conf.split("location ^~ /api/v1/slicing/browser/runtime/ {", 1)[
            1
        ].split("}", 1)[0]
        assert "proxy_pass http://api:8000;" in block
        assert "proxy_set_header X-Forwarded-Proto $ps_forwarded_proto;" in block
        assert "try_files" not in block
        assert "gzip off;" in block

    def test_pdf_worker_modules_revalidate_their_response_headers(self) -> None:
        """A corrected module MIME type must not stay stale in browser caches."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()
        mjs_location = conf.split(r"location ~* \.mjs$ {", 1)[1].split("}", 1)[0]

        assert "default_type application/javascript;" in mjs_location
        assert "immutable" not in mjs_location

    def test_frontend_nginx_preserves_upstream_forwarded_proto(self) -> None:
        """Forwarded HTTPS scheme must not be downgraded to plain HTTP by nginx."""
        conf = (_root() / "frontend" / "nginx.conf").read_text()

        assert "map $http_x_forwarded_proto $ps_forwarded_proto" in conf
        forwarded = re.findall(r"proxy_set_header X-Forwarded-Proto ([^;]+);", conf)
        assert len(forwarded) == conf.count("proxy_pass ")
        assert set(forwarded) == {"$ps_forwarded_proto"}

    def test_frontend_sets_browser_security_headers(self) -> None:
        conf = (_root() / "frontend" / "security-headers.conf").read_text()

        assert "Content-Security-Policy" in conf
        assert "frame-ancestors 'none'" in conf
        assert 'X-Content-Type-Options "nosniff"' in conf
        assert 'Referrer-Policy "strict-origin-when-cross-origin"' in conf
        assert "Permissions-Policy" in conf

    def test_frontend_csp_compiles_webassembly_but_never_evaluates_script(
        self,
    ) -> None:
        """The viewer's mesh decoder is WebAssembly; script eval stays refused."""
        conf = (_root() / "frontend" / "security-headers.conf").read_text()
        (policy,) = re.findall(r'Content-Security-Policy "([^"]*)"', conf)
        directives = dict(
            directive.strip().split(" ", 1) for directive in policy.split(";")
        )

        assert directives["script-src"] == "'self' 'wasm-unsafe-eval'"
        assert "'unsafe-eval'" not in policy.split()

    def test_preview_blobs_are_allowed_by_frontend_csp(self) -> None:
        conf = (_root() / "frontend" / "security-headers.conf").read_text()

        assert "connect-src 'self' blob:;" in conf

    def test_video_preview_blobs_are_allowed_by_frontend_csp(self) -> None:
        conf = (_root() / "frontend" / "security-headers.conf").read_text()

        assert "media-src 'self' blob:;" in conf


def _default_request_ceiling_mb() -> int:
    """What the backend will accept for a whole request, in whole MiB.

    Derived rather than written down, so the deployment files are checked against
    the code's own arithmetic instead of a number somebody remembered.
    """
    from app.core.config import MULTIPART_OVERHEAD_BYTES, Settings

    return Settings().max_upload_mb + MULTIPART_OVERHEAD_BYTES // (1024 * 1024)


class TestFrontendDockerfile:
    def test_frontend_image_defaults_to_the_backend_request_ceiling(self) -> None:
        """nginx bounds the *request*, so its default must clear the per-file cap.

        Set to the per-file number, nginx answers a file at exactly the documented
        limit with its own HTML 413 — the request carrying that file is larger than
        the file — and the API never gets to say `upload_too_large`.
        """
        dockerfile = (_root() / "frontend" / "Dockerfile").read_text()

        assert (
            "COPY nginx.conf /etc/nginx/templates/default.conf.template" in dockerfile
        )
        assert (
            f"ENV NGINX_CLIENT_MAX_BODY_SIZE={_default_request_ceiling_mb()}m"
            in dockerfile
        )


class TestComposeFiles:
    @pytest.mark.parametrize(
        "compose_file",
        [
            "docker-compose.advanced.yml",
            "deploy/manual-testing/compose.yml",
        ],
    )
    def test_every_deployment_gives_the_proxy_multipart_headroom(
        self, compose_file: str
    ) -> None:
        compose = (REPO_ROOT / compose_file).read_text()

        assert (
            f"NGINX_CLIENT_MAX_BODY_SIZE: ${{VAULT_MAX_REQUEST_MB:-{_default_request_ceiling_mb()}}}m"
            in compose.replace('"', "")
        )

    def test_compose_wires_the_backend_upload_cap_from_one_setting(self) -> None:
        compose = (REPO_ROOT / "docker-compose.advanced.yml").read_text()

        assert "VAULT_MAX_UPLOAD_MB: ${VAULT_MAX_UPLOAD_MB:-512}" in compose

    def test_the_example_env_documents_the_request_ceiling(self) -> None:
        """Two knobs with a relationship between them is only safe if it is written down."""
        example = (REPO_ROOT / ".env.example").read_text()

        assert f"# VAULT_MAX_REQUEST_MB={_default_request_ceiling_mb()}" in example

    @pytest.mark.parametrize(
        "compose_file",
        [
            "docker-compose.advanced.yml",
            "deploy/manual-testing/compose.yml",
        ],
    )
    def test_every_deployment_wires_the_runtime_file_owner(
        self, compose_file: str
    ) -> None:
        """The container writes the vault as a uid the host has to be able to read.

        The image drops to an unprivileged user, so every file it creates in a
        bind-mounted volume is owned by that uid. A self-hoster whose host user
        is not 10001 gets a vault they cannot read or back up from the host, and
        the only fix is a `chown -R` after the fact. `PUID`/`PGID` are how they
        say who they are, and a compose file that omits them silently takes the
        default — which is why this checks every stack rather than the one a
        contributor happened to edit.
        """
        config = yaml.safe_load((_root() / compose_file).read_text())

        environment = config["services"]["api"]["environment"]
        assert environment["PUID"] == "${PUID:-10001}"
        assert environment["PGID"] == "${PGID:-10001}"

    def test_advanced_deployment_does_not_publish_api_port(self) -> None:
        root = _root()
        config = yaml.safe_load((root / "docker-compose.advanced.yml").read_text())
        api = config["services"]["api"]
        assert "ports" not in api
        assert api["expose"] == ["8000"]

    def test_optional_stateful_services_do_not_publish_host_ports(self) -> None:
        root = _root()
        default_config = yaml.safe_load(
            (root / "docker-compose.advanced.yml").read_text()
        )
        for service_name in ("postgres", "seaweedfs"):
            assert "ports" not in default_config["services"][service_name]

        migration_config = yaml.safe_load(
            (root / "deploy/minio-migration/compose.yml").read_text()
        )
        assert "ports" not in migration_config["services"]["minio"]

    def test_legacy_migration_uses_the_same_pinned_release_from_official_quay(
        self,
    ) -> None:
        config = yaml.safe_load(
            (_root() / "deploy/minio-migration/compose.yml").read_text()
        )
        assert config["services"]["minio"]["image"] == (
            "quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z@"
            "sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e"
        )


class TestBackendDockerfile:
    def test_backend_uv_toolchain_image_is_immutable(self) -> None:
        dockerfile = (_root() / "backend" / "Dockerfile").read_text()

        assert "ghcr.io/astral-sh/uv:latest" not in dockerfile
        assert (
            "ghcr.io/astral-sh/uv:0.13.9@"
            "sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d"
            in dockerfile
        )

    def test_backend_runtime_uv_fallback_uses_user_writable_cache(self) -> None:
        dockerfile = (_root() / "backend" / "Dockerfile").read_text()
        entrypoint = (_root() / "backend" / "docker-entrypoint.sh").read_text()

        runtime_cache = "ENV UV_CACHE_DIR=/tmp/printstash-uv-cache"
        assert runtime_cache in dockerfile
        assert "UV_NO_SYNC=1" in dockerfile
        assert dockerfile.index(runtime_cache) > dockerfile.index("useradd")
        assert 'CMD ["/app/.venv/bin/uvicorn"' in dockerfile
        assert "/app/.venv/bin/python -m app.db.migrate" in entrypoint

    def test_full_image_builds_every_advertised_opendal_transport(self) -> None:
        dockerfile = (_root() / "backend" / "Dockerfile").read_text()

        services_line = next(
            line
            for line in dockerfile.splitlines()
            if line.startswith("ARG OPENDAL_SERVICES=")
        )
        for feature in (
            "services-memory",
            "services-webdav",
            "services-s3",
            "services-gdrive",
        ):
            assert feature in services_line
        # Every registered OpenDAL service is constructed at build time.
        assert "-m app.modules.storage.transports.compiled" in dockerfile
        # SFTP stays on AsyncSSH, never OpenDAL's SFTP service.
        assert "import opendal, asyncssh" in dockerfile
        assert "services-sftp" not in services_line

    def test_runtime_images_use_unprivileged_users(self) -> None:
        """Neither runtime container may still be root when it serves traffic.

        A container running as root turns any RCE into host access. The backend
        starts as root on purpose — it has to `chown` the bind-mounted vault to
        whatever uid the operator asked for — so what matters is that it hands
        off: it re-execs itself through `setpriv` under the requested identity, and
        the second pass refuses to continue if it is still not that identity.
        """
        root = _root()
        backend = (root / "backend" / "Dockerfile").read_text()
        frontend = (root / "frontend" / "Dockerfile").read_text()
        entrypoint = (root / "backend" / "docker-entrypoint.sh").read_text()

        assert 'exec setpriv --reuid="$PUID" --regid="$PGID"' in entrypoint
        # The re-exec is only a hand-off if the second pass verifies it landed.
        assert (
            'if [ "$(id -u)" != "$PUID" ] || [ "$(id -g)" != "$PGID" ]; then'
            in entrypoint
        )
        assert "useradd" in backend
        assert "nginxinc/nginx-unprivileged:alpine" in frontend


def _api_location(conf: str, path: str) -> str:
    """The body of the location nginx picks for an API path.

    nginx takes the first matching regex location in file order, and only then
    the longest prefix, which for these paths is the general API proxy.
    """
    for pattern, body in re.findall(r"location ~ (\S+) \{\n(.*?)\n  \}", conf, re.S):
        if re.search(pattern, path):
            return body
    return conf.split("location /api/v1/ {", 1)[1].split("}", 1)[0]


def _has_free_form(schema: dict[str, Any]) -> bool:
    if schema.get("type") == "object" and "properties" not in schema:
        return not isinstance(schema.get("additionalProperties"), dict)
    children = [*schema.get("properties", {}).values()]
    children += [schema[key] for key in ("items",) if key in schema]
    children += [c for key in ("anyOf", "oneOf", "allOf") for c in schema.get(key, [])]
    return any(_has_free_form(child) for child in children)


def _collect_fields(
    spec: dict[str, Any], schema: dict[str, Any], fields: set[str], seen: set[str]
) -> None:
    """Every property name a response schema can carry, through references."""
    reference = schema.get("$ref")
    if reference is not None:
        if reference in seen:
            return
        seen.add(reference)
        name = reference.rsplit("/", 1)[-1]
        _collect_fields(spec, spec["components"]["schemas"][name], fields, seen)
        return
    for name, child in schema.get("properties", {}).items():
        fields.add(name)
        _collect_fields(spec, child, fields, seen)
    for key in ("items", "additionalProperties"):
        child = schema.get(key)
        if isinstance(child, dict):
            _collect_fields(spec, child, fields, seen)
    for key in ("anyOf", "oneOf", "allOf"):
        for child in schema.get(key, []):
            _collect_fields(spec, child, fields, seen)
