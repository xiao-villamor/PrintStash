"""Rebuild the v0.12.1 data root that the upgrade test starts from.

    cd backend && uv run python -m tests.e2e.build_released_v0121

It checks the v0.12.1 tag out in a throwaway worktree with its own virtual
environment, runs that application, fills it through its own API with synthetic
data, records what it serves and archives the data root it leaves. Rebuilding is
a deliberate act: it replaces the expected values of the upgrade test, so do it
only to cover more of the old version, never to make a red test pass.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
import trimesh
from PIL import Image

from tests.e2e._released_v0121 import (
    ARCHIVE_NAME,
    CONTAINER_ROOT,
    DATABASE,
    EDITOR,
    FIXTURE_DIR,
    MEMBER,
    OWNER,
    PASSWORD,
    SECRETS_KEY,
    SERVED_NAME,
    Installation,
    finished_job,
    read_library,
    read_members,
    relocate,
    sign_in,
)
from tests.paths import FIXTURES_DIR, REPO_ROOT

TAG = "v0.12.1"
PYTHON = "3.11"
SETUP_TOKEN = "synthetic-setup-token-0121"
UNREACHABLE_PRINTER = "http://127.0.0.1:9"


def _run(*command: str, cwd: Path = REPO_ROOT) -> None:
    environment = {
        key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"
    }
    subprocess.run(command, cwd=cwd, env=environment, check=True)


@contextmanager
def _released_backend(workspace: Path) -> Iterator[Path]:
    source = workspace / "source"
    _run("git", "worktree", "add", "--detach", str(source), TAG)
    try:
        backend = source / "backend"
        _run("uv", "sync", "--frozen", "--no-dev", "--python", PYTHON, cwd=backend)
        yield backend
    finally:
        _run("git", "worktree", "remove", "--force", str(source))


def _installation(root: Path, backend: Path) -> Installation:
    return Installation(
        root=root,
        backend=backend,
        python=str(backend / ".venv/bin/python"),
        settings={
            "VAULT_DATA_DIR": str(root / "files"),
            "VAULT_THUMB_DIR": str(root / "thumbs"),
            "VAULT_STAGING_DIR": str(root / "staging"),
            "VAULT_BACKUP_DIR": str(root / "backups"),
            "VAULT_DB_URL": f"sqlite:///{root / DATABASE}",
            "VAULT_SECRETS_KEY_FILE": str(root / SECRETS_KEY),
            "VAULT_SETUP_TOKEN": SETUP_TOKEN,
        },
    )


class _Library:
    """Writes to v0.12.1 as its owner and stops at the first refusal."""

    def __init__(self, api: httpx.Client) -> None:
        self._api = api
        self._send(
            "POST",
            "setup",
            json={
                "setup_token": SETUP_TOKEN,
                "username": OWNER,
                "password": PASSWORD,
                "storage_backend": "local",
            },
        )
        self._headers = sign_in(api, OWNER)

    def _send(self, method: str, path: str, **request) -> httpx.Response:
        answer = self._api.request(method, path, **request)
        assert answer.is_success, (method, path, answer.status_code, answer.text[:400])
        return answer

    def write(self, method: str, path: str, **request) -> dict:
        answer = self._send(method, path, headers=self._headers, **request)
        return answer.json() if answer.content else {}

    def ingest(self, kind: str, filename: str, content: bytes, **fields: str) -> int:
        """Upload one Artifact and return the id of the Model it created."""
        accepted = self.write(
            "POST", f"ingest/{kind}", files={"file": (filename, content)}, data=fields
        )
        job = finished_job(
            self._api, f"ingest/jobs/{accepted['job_id']}", self._headers
        )
        assert job["state"] == "completed", job
        return job["model_id"]


def _mesh(mesh: trimesh.Trimesh | trimesh.Scene, file_type: str) -> bytes:
    exported = mesh.export(file_type=file_type)
    return exported if isinstance(exported, bytes) else exported.encode()


def _gcode(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def _fill(api: httpx.Client) -> None:
    library = _Library(api)
    workshop, jigs, private = _fill_collections(library)
    bracket = library.ingest(
        "model",
        "bracket.stl",
        _mesh(trimesh.creation.box((40, 20, 10)), "stl"),
        model_name="Bracket",
        collection=workshop["path"],
        tags="functional,pla",
    )
    library.ingest(
        "model",
        "Größe ring №1.stl",
        _mesh(trimesh.creation.annulus(8, 14, 6), "stl"),
        model_name="Größe ring №1",
        collection=jigs["path"],
        tags="functional",
    )
    library.ingest(
        "model",
        "ball.3mf",
        _mesh(trimesh.Scene([trimesh.creation.icosphere(3, 12)]), "3mf"),
        model_name="Ball",
    )
    library.ingest(
        "model",
        "knob.obj",
        _mesh(trimesh.creation.cylinder(9, 12), "obj"),
        model_name="Knob",
        collection=private["path"],
    )
    spatula = library.ingest(
        "orca",
        "spatula.gcode",
        _gcode("real_prusa_mk4_spatula.gcode"),
        model_name="Spatula",
        collection=workshop["path"],
        tags="kitchen",
    )
    library.ingest(
        "orca",
        "benchy.gcode",
        _gcode("real_orca_ender3_benchy.gcode"),
        model_name="Benchy",
    )
    discarded = library.ingest(
        "model",
        "discarded.stl",
        _mesh(trimesh.creation.box((5, 5, 5)), "stl"),
        model_name="Discarded",
    )
    library.write("DELETE", f"models/{discarded}")
    library.write("PUT", f"models/{spatula}/star")
    library.write(
        "PATCH",
        f"models/{bracket}",
        json={
            "description": "Holds a shelf.\n\nLínea dos, **bold**.",
            "source_url": "https://example.com/bracket",
        },
    )
    _fill_revisions(library, bracket, spatula)
    _fill_documents(library, workshop["id"])
    _fill_print_history(library, bracket)


def _fill_collections(library: _Library) -> tuple[dict, dict, dict]:
    workshop = library.write("POST", "collections", json={"name": "Workshop"})
    jigs = library.write(
        "POST", "collections", json={"name": "Jigs é ñ", "parent_id": workshop["id"]}
    )
    private = library.write("POST", "collections", json={"name": "Private"})
    cover = io.BytesIO()
    Image.new("RGB", (64, 48), (180, 90, 20)).save(cover, "PNG")
    image = library.write(
        "POST",
        f"collections/{workshop['id']}/images",
        files={"file": ("cover.png", cover.getvalue(), "image/png")},
    )
    library.write(
        "PUT",
        f"collections/{workshop['id']}/readme",
        json={"readme": f"# Workshop\n\nNotas ñ.\n\n![cover]({image['url']})\n"},
    )
    for username, collection, role in (
        (MEMBER, workshop, "view"),
        (EDITOR, jigs, "edit"),
    ):
        user = library.write(
            "POST", "admin/users", json={"username": username, "password": PASSWORD}
        )
        library.write(
            "PUT",
            f"collections/{collection['id']}/permissions/{user['id']}",
            json={"role": role},
        )
    return workshop, jigs, private


def _fill_revisions(library: _Library, bracket: int, spatula: int) -> None:
    second_slice = _gcode("real_prusa_mk4_spatula.gcode") + b"; second slice\n"
    for model, filename, content, fields in (
        (
            bracket,
            "bracket-draft.gcode",
            _gcode("sample.gcode"),
            {"revision_label": "Draft 0.3", "revision_notes": "First try"},
        ),
        (
            bracket,
            "bracket-strong.gcode",
            _gcode("cura_sample.gcode"),
            {
                "revision_label": "Strong walls",
                "revision_status": "known_good",
                "is_recommended": "true",
            },
        ),
        (
            spatula,
            "spatula-second.gcode",
            second_slice,
            {
                "revision_label": "Second slice",
                "revision_status": "failed",
                "revision_notes": "Warped at the corner",
            },
        ),
    ):
        library.write(
            "POST",
            f"models/{model}/gcode-revisions",
            files={"file": (filename, content)},
            data=fields,
        )


def _fill_documents(library: _Library, collection_id: int) -> None:
    library.write(
        "POST",
        "documents",
        json={
            "name": "Assembly",
            "collection_id": collection_id,
            "body": "# Assembly\n\n1. Screw it.",
        },
    )
    manual = b"%PDF-1.4\n%synthetic\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    library.write(
        "POST",
        "documents/upload",
        files={"file": ("manual.pdf", manual, "application/pdf")},
        data={"collection_id": str(collection_id)},
    )


def _fill_print_history(library: _Library, bracket: int) -> None:
    printer = library.write(
        "POST",
        "printers",
        json={
            "name": "Old Voron",
            "provider": "moonraker",
            "moonraker_url": UNREACHABLE_PRINTER,
            "api_key": "synthetic-printer-key",
        },
    )
    files = {
        file["original_filename"]: file["id"]
        for file in library.write("GET", f"models/{bracket}")["files"]
    }
    for job in (
        {
            "printer_id": printer["id"],
            "file_id": files["bracket-draft.gcode"],
            "state": "failed",
            "error": "Spaghetti",
            "started_at": "2026-05-01T10:00:00Z",
            "finished_at": "2026-05-01T10:30:00Z",
        },
        {
            "printer_name": "Borrowed Prusa",
            "file_id": files["bracket-strong.gcode"],
            "state": "completed",
            "spool_id": 7,
            "spool_name": "PLA Orange",
            "started_at": "2026-05-02T10:00:00Z",
            "finished_at": "2026-05-02T12:00:00Z",
        },
    ):
        library.write("POST", f"models/{bracket}/print-jobs", json=job)


def _detach_from_this_machine(root: Path) -> None:
    """Leave the stopped database in one file, with the paths of the container.

    VACUUM drops the freed pages, which still hold the paths they had here.
    """
    database = root / DATABASE
    relocate(database, str(root), CONTAINER_ROOT)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("VACUUM")
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("PRAGMA journal_mode = WAL")
    private = [str(root), str(REPO_ROOT), str(Path.home()), socket.gethostname()]
    for path in filter(Path.is_file, root.rglob("*")):
        content = path.read_bytes()
        found = [text for text in private if text.encode() in content]
        assert not found, f"{path.relative_to(root)} names this machine: {found}"


def _anonymous(member: tarfile.TarInfo) -> tarfile.TarInfo:
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    return member


def build(output: Path) -> None:
    """Write the archive and the answers v0.12.1 gave over it into *output*."""
    with tempfile.TemporaryDirectory(prefix="printstash-0121-") as temporary:
        workspace = Path(temporary).resolve()
        root = workspace / "root"
        (root / DATABASE).parent.mkdir(parents=True)
        with _released_backend(workspace) as backend:
            released = _installation(root, backend)
            migrated = released.migrate()
            assert migrated.returncode == 0, migrated.stderr
            with released.serve() as api:
                _fill(api)
                served = {
                    "owner": read_library(api),
                    "members": read_members(api, (MEMBER, EDITOR)),
                }
        _detach_from_this_machine(root)
        archive = workspace / ARCHIVE_NAME
        with tarfile.open(archive, "w:xz") as bundle:
            for child in sorted(root.iterdir()):
                bundle.add(child, arcname=child.name, filter=_anonymous)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        output.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive, output / ARCHIVE_NAME)
        (output / SERVED_NAME).write_text(
            json.dumps(
                {"archive_sha256": digest, **served}, indent=2, ensure_ascii=False
            )
            + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=FIXTURE_DIR)
    build(parser.parse_args().output)
