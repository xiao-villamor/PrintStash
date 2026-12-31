"""The data root v0.12.1 wrote, and how any version serves the library in it.

``read_library`` and ``read_members`` run against v0.12.1 when the fixture is
built and against the current version when the upgrade is tested, so both sides
describe the library in the same words. They only read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from tests.paths import BACKEND_DIR, FIXTURES_DIR

FIXTURE_DIR = FIXTURES_DIR / "released-v0.12.1"
ARCHIVE_NAME = "data-root.tar.xz"
SERVED_NAME = "served.json"

OWNER = "old-owner"
MEMBER = "old-member"
EDITOR = "old-editor"
PASSWORD = "old-synthetic-pass-0121"

DATABASE = Path("db/printstash.sqlite")
SECRETS_KEY = Path("db/.printstash-secrets-key")
STORED_FILES = ("files", "thumbs")
CONTAINER_ROOT = "/data"
_ROOT_CHILDREN = ("files", "thumbs", "staging", "backups", "db")

_REVISION_FIELDS = (
    "original_filename",
    "file_type",
    "version",
    "size_bytes",
    "sha256",
    "gcode_revision_number",
    "revision_label",
    "revision_notes",
    "revision_status",
    "is_recommended",
    "uploaded_at",
)
_METADATA_FIELDS = (
    "bbox_x_mm",
    "bbox_y_mm",
    "bbox_z_mm",
    "triangle_count",
    "estimated_time_s",
    "filament_length_mm",
    "filament_weight_g",
    "layer_height_mm",
    "material_type",
    "nozzle_temperature_c",
    "bed_temperature_c",
    "printer_model",
    "slicer_name",
    "slicer_version",
)
_PRINT_JOB_FIELDS = (
    "state",
    "error",
    "printer_name",
    "revision_label",
    "spool_id",
    "spool_name",
    "started_at",
    "finished_at",
)
_COLLECTION_IMAGE = re.compile(r"/api/v1/(collections/\d+/images/[^)\s]+)")


def served_by_v0121(fixture: Path = FIXTURE_DIR) -> dict[str, Any]:
    """What v0.12.1 answered over the archived data root."""
    return json.loads((fixture / SERVED_NAME).read_text(encoding="utf-8"))


def restore(destination: Path, fixture: Path = FIXTURE_DIR) -> Path:
    """Unpack the archived data root and give it *destination* as its address.

    v0.12.1 stored absolute paths. The archive holds the ones its container
    wrote, under ``/data``; a test has no such mount, so they are moved once,
    before anything of the current version runs.
    """
    archive = fixture / ARCHIVE_NAME
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    expected = served_by_v0121(fixture)["archive_sha256"]
    assert digest == expected, (
        f"{archive.name} is not the archive served.json describes: "
        f"{digest} instead of {expected}. Rebuild both together with "
        "python -m tests.e2e.build_released_v0121"
    )
    destination.mkdir()
    with tarfile.open(archive) as bundle:
        bundle.extractall(destination, filter="data")
    relocate(destination / DATABASE, CONTAINER_ROOT, str(destination))
    return destination


def relocate(database: Path, source: str, target: str) -> None:
    """Rewrite every stored path below *source* to the same path below *target*."""
    with closing(sqlite3.connect(database)) as connection, connection:
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        for (table,) in tables:
            columns = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
            for column in (row[1] for row in columns):
                for child in _ROOT_CHILDREN:
                    connection.execute(
                        f'UPDATE "{table}" SET "{column}" = '
                        f'replace("{column}", :source, :target) '
                        f"WHERE typeof(\"{column}\") = 'text' "
                        f'AND instr("{column}", :source)',
                        {"source": f"{source}/{child}", "target": f"{target}/{child}"},
                    )


@dataclass(frozen=True)
class Installation:
    """One version of PrintStash over one data root, run as its container runs it."""

    root: Path
    settings: Mapping[str, str]
    python: str = sys.executable
    backend: Path = BACKEND_DIR

    @property
    def _environment(self) -> dict[str, str]:
        """Its own settings: none of the test run, nor of a ``.env`` in a checkout."""
        inherited = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("VAULT_")
        }
        return {**inherited, **self.settings, "PYTHONPATH": str(self.backend)}

    def migrate(self) -> subprocess.CompletedProcess[str]:
        """Run the first step of every container start."""
        return subprocess.run(
            [self.python, "-m", "app.db.migrate"],
            cwd=self.root,
            env=self._environment,
            capture_output=True,
            text=True,
            timeout=180,
        )

    @contextmanager
    def serve(self) -> Iterator[httpx.Client]:
        """Run the application until the block ends."""
        log = self.root.with_name(f"{self.root.name}-api.log")
        with socket.socket() as listener, log.open("w", encoding="utf-8") as output:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            command = [self.python, "-m", "uvicorn", "app.main:app", "--fd"]
            process = subprocess.Popen(
                [*command, str(listener.fileno())],
                cwd=self.root,
                env=self._environment,
                pass_fds=(listener.fileno(),),
                stdout=output,
                stderr=output,
            )
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}/api/v1/",
                    timeout=60,
                    trust_env=False,
                ) as api:
                    _await_ready(api, process, log)
                    yield api
            finally:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _await_ready(api: httpx.Client, process: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + 120
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if api.get("setup/status").is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"the API did not start:\n{log.read_text()[-4000:]}")


def sign_in(api: httpx.Client, username: str) -> dict[str, str]:
    """The bearer header of *username*, who still has the password v0.12.1 stored."""
    answer = api.post("auth/login", json={"username": username, "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def stored_files(root: Path) -> dict[str, str]:
    """The digest of every file the library and the stored credentials need."""
    paths = [root / SECRETS_KEY]
    for child in STORED_FILES:
        paths.extend(filter(Path.is_file, sorted((root / child).rglob("*"))))
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in paths
    }


def contents(root: Path) -> dict[str, str]:
    """A digest of every stored file, of every table's rows and of the schema."""
    digests = stored_files(root)
    with closing(sqlite3.connect(root / DATABASE)) as connection:
        schema = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        digests["schema"] = hashlib.sha256(repr(schema).encode()).hexdigest()
        for table in (name for kind, name, _ in schema if kind == "table"):
            rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
            digests[f"table {table}"] = hashlib.sha256(repr(rows).encode()).hexdigest()
    return digests


def finished_job(api: httpx.Client, path: str, headers: dict[str, str]) -> dict:
    """Follow the Job at *path* until it settles and return its last status."""
    deadline = time.monotonic() + 120
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = _read(api, path, headers)
        if status["state"] in {"completed", "failed", "cancelled", "error"}:
            return status
        time.sleep(0.1)
    raise AssertionError(f"the job did not settle: {status}")


def _read(api: httpx.Client, path: str, headers: dict[str, str]) -> Any:
    answer = api.get(path, headers=headers)
    assert answer.status_code == 200, (path, answer.status_code, answer.text[:400])
    return answer.json()


def downloaded(api: httpx.Client, path: str, headers: dict[str, str]) -> str:
    """The SHA-256 of the bytes served at *path*, or the status that refused them."""
    answer = api.get(path, headers=headers)
    if answer.status_code != 200:
        return f"HTTP {answer.status_code}"
    return hashlib.sha256(answer.content).hexdigest()


def _only(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: row[field] for field in fields}


def _model_details(api: httpx.Client, headers: dict[str, str]) -> list[dict[str, Any]]:
    listed = _read(api, "models", headers)
    details = [_read(api, f"models/{model['id']}", headers) for model in listed]
    for model in details:
        model["files"].sort(key=lambda file: file["id"])
    return sorted(details, key=lambda model: model["name"])


def _artifact_paths(models: list[dict[str, Any]]) -> dict[str, str]:
    return {
        f"{model['name']}/{file['original_filename']}": f"files/{file['id']}/download"
        for model in models
        for file in model["files"]
    }


def read_artifacts(api: httpx.Client) -> dict[str, str]:
    """The SHA-256 of every Artifact its owner downloads."""
    headers = sign_in(api, OWNER)
    paths = _artifact_paths(_model_details(api, headers))
    return {name: downloaded(api, path, headers) for name, path in paths.items()}


def read_library(api: httpx.Client) -> dict[str, Any]:
    """Everything the owner of the library finds in it, by section."""
    headers = sign_in(api, OWNER)
    models = _model_details(api, headers)
    collections = _read(api, "collections", headers)
    documents = _read(api, "documents", headers)
    return {
        "models": [
            {
                "tags": sorted(model["tags"]),
                **_only(
                    model,
                    (
                        "name",
                        "slug",
                        "description",
                        "source_url",
                        "collection",
                        "starred",
                    ),
                ),
            }
            for model in models
        ],
        "revisions": {
            model["name"]: [
                _only(file, _REVISION_FIELDS)
                | {"metadata": _only(file["metadata"], _METADATA_FIELDS)}
                for file in model["files"]
            ]
            for model in models
        },
        "artifact_sha256": {
            name: downloaded(api, path, headers)
            for name, path in _artifact_paths(models).items()
        },
        "previews": [
            f"{model['name']}/{file['original_filename']}"
            for model in models
            for file in model["files"]
            if api.get(f"files/{file['id']}/thumbnail", headers=headers).is_success
        ],
        "print_jobs": {
            model["name"]: _print_jobs(api, model, headers) for model in models
        },
        "trash": sorted(entry["name"] for entry in _read(api, "models/trash", headers)),
        "collections": [
            _collection(api, collection, headers) for collection in collections
        ],
        "tags": [
            _only(tag, ("name", "slug", "model_count"))
            for tag in _read(api, "tags", headers)
        ],
        "documents": [
            _document(api, document["id"], headers)
            for document in sorted(documents, key=lambda document: document["name"])
        ],
        "printers": [
            _only(printer, ("name", "provider", "moonraker_url", "has_api_key"))
            for printer in _read(api, "printers", headers)
        ],
        "users": sorted(
            (
                _only(user, ("username", "is_superuser", "is_active"))
                for user in _read(api, "admin/users", headers)
            ),
            key=lambda user: user["username"],
        ),
    }


def _print_jobs(
    api: httpx.Client, model: dict[str, Any], headers: dict[str, str]
) -> list[dict[str, Any]]:
    filenames = {file["id"]: file["original_filename"] for file in model["files"]}
    jobs = _read(api, f"models/{model['id']}/print-jobs", headers)
    return [
        {"artifact": filenames[job["file_id"]], **_only(job, _PRINT_JOB_FIELDS)}
        for job in sorted(jobs, key=lambda job: job["id"])
    ]


def _collection(
    api: httpx.Client, collection: dict[str, Any], headers: dict[str, str]
) -> dict[str, Any]:
    base = f"collections/{collection['id']}"
    readme = _read(api, f"{base}/readme", headers)["readme"]
    return {
        **_only(collection, ("path", "name", "model_count")),
        "readme": readme,
        "image_sha256": [
            downloaded(api, image, headers)
            for image in _COLLECTION_IMAGE.findall(readme or "")
        ],
        "permissions": {
            grant["username"]: grant["role"]
            for grant in _read(api, f"{base}/permissions", headers)
        },
    }


def _document(
    api: httpx.Client, document_id: int, headers: dict[str, str]
) -> dict[str, Any]:
    document = _read(api, f"documents/{document_id}", headers)
    return {
        **_only(document, ("name", "kind", "collection", "body", "filename")),
        "file_sha256": downloaded(api, f"documents/{document_id}/file", headers)
        if document["filename"]
        else None,
    }


def read_members(api: httpx.Client, usernames: Iterable[str]) -> dict[str, Any]:
    """What each member reaches, asking by id for every Artifact the owner has."""
    artifacts = _artifact_paths(_model_details(api, sign_in(api, OWNER)))
    return {
        username: _read_member(api, sign_in(api, username), artifacts)
        for username in usernames
    }


def _read_member(
    api: httpx.Client, headers: dict[str, str], artifacts: Mapping[str, str]
) -> dict[str, list[str]]:
    return {
        "collections": [
            f"{collection['path']} ({collection['effective_role']})"
            for collection in _read(api, "collections", headers)
        ],
        "models": sorted(model["name"] for model in _read(api, "models", headers)),
        "artifacts": [
            name
            for name, path in artifacts.items()
            if api.get(path, headers=headers).is_success
        ],
    }
