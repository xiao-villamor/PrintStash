"""Track editable Orca project saves without depending on the Orca runtime."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from email.message import Message
from email.utils import collapse_rfc2231_value
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4


@dataclass(frozen=True)
class OpenRequest:
    source_id: int
    file_id: int


def _origin(url: str) -> tuple[str, str, int]:
    value = urlsplit(url)
    if (
        value.scheme not in {"http", "https"}
        or not value.hostname
        or value.username is not None
        or value.path not in {"", "/"}
        or value.query
        or value.fragment
    ):
        raise ValueError("Invalid PrintStash origin")
    return (
        value.scheme,
        value.hostname,
        value.port or (443 if value.scheme == "https" else 80),
    )


def parse_open_request(encoded: str, configured_url: str) -> OpenRequest:
    """Accept a bounded, uncredentialed request for the configured server only."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,8192}", encoded):
        raise ValueError("Invalid PrintStash open request")
    try:
        data = json.loads(
            base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
            )
        )
        if not isinstance(data, dict) or data.keys() != {
            "origin",
            "source_id",
            "file_id",
        }:
            raise ValueError
        if not isinstance(data["origin"], str) or _origin(data["origin"]) != _origin(
            configured_url
        ):
            raise ValueError
        for key in ("source_id", "file_id"):
            if type(data[key]) is not int or not 0 < data[key] <= 2**63 - 1:
                raise ValueError
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid PrintStash open request") from exc
    return OpenRequest(data["source_id"], data["file_id"])


@dataclass(frozen=True)
class ProjectSource:
    server: str
    account: str
    source_id: int


@dataclass(frozen=True)
class PendingSave:
    source: ProjectSource
    operation_id: str
    filename: str
    path: Path


@dataclass(frozen=True)
class PendingPrint:
    source: ProjectSource
    path: Path
    details: dict


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class ProjectQueue:
    """One ordered queue per plugin installation, with immutable upload copies."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.journal = self.root / "project-state.json"
        self._lock = RLock()

    def _read(self) -> dict:
        try:
            return json.loads(self.journal.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"paths": {}, "pending": []}

    def _write(self, state: dict) -> None:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.root, encoding="utf-8", delete=False
        ) as file:
            temporary = Path(file.name)
            try:
                json.dump(state, file)
                file.flush()
                os.fsync(file.fileno())
                file.close()
                temporary.replace(self.journal)
            finally:
                temporary.unlink(missing_ok=True)

    def bind(self, path: Path, source: ProjectSource) -> None:
        with self._lock:
            state = self._read()
            state["paths"][str(path.resolve())] = {
                "source": asdict(source),
                "digest": _digest(path),
            }
            self._write(state)

    def lookup(self, path: Path) -> ProjectSource | None:
        # A different file can occupy the same path after Orca has restarted.
        with self._lock:
            entry = self._read()["paths"].get(str(path.resolve()))
            try:
                if entry is not None and entry["digest"] == _digest(path):
                    return ProjectSource(**entry["source"])
            except FileNotFoundError:
                pass
            return None

    def enqueue(
        self, previous_path: Path, saved_path: Path, *, publish: bool = True
    ) -> PendingSave | None:
        """Keep the saved file linked and snapshot it when the project was edited."""
        with self._lock:
            state = self._read()
            entry = state["paths"].get(str(previous_path.resolve()))
            if entry is None:
                return None
            source = ProjectSource(**entry["source"])
            if not publish:
                # Orca can rewrite the ZIP even when the project is unchanged.
                saved_key = str(saved_path.resolve())
                updated = {"source": entry["source"], "digest": _digest(saved_path)}
                if state["paths"].get(saved_key) != updated:
                    state["paths"][saved_key] = updated
                    self._write(state)
                return None
            operation_id = uuid4().hex
            snapshot = self.root / f"{operation_id}.3mf"
            try:
                digest = hashlib.sha256()
                with saved_path.open("rb") as original, snapshot.open("xb") as copy:
                    for block in iter(lambda: original.read(1024 * 1024), b""):
                        digest.update(block)
                        copy.write(block)
                    copy.flush()
                    os.fsync(copy.fileno())
                saved_key = str(saved_path.resolve())
                checksum = digest.hexdigest()
                if checksum == entry["digest"]:
                    if state["paths"].get(saved_key) != entry:
                        state["paths"][saved_key] = entry
                        self._write(state)
                    snapshot.unlink()
                    return None
                state["pending"].append(
                    {
                        "operation_id": operation_id,
                        "filename": saved_path.name,
                        "source": entry["source"],
                    }
                )
                state["paths"][saved_key] = {
                    "source": entry["source"],
                    "digest": checksum,
                }
                self._write(state)
            except Exception:
                snapshot.unlink(missing_ok=True)
                raise
            return PendingSave(source, operation_id, saved_path.name, snapshot)

    def pending(self, server: str, account: str) -> list[PendingSave]:
        with self._lock:
            result = []
            for entry in self._read()["pending"]:
                source = ProjectSource(**entry["source"])
                if source.server == server and source.account == account:
                    identity = UUID(entry["operation_id"]).hex
                    result.append(
                        PendingSave(
                            source,
                            identity,
                            entry["filename"],
                            self.root / f"{identity}.3mf",
                        )
                    )
            return result

    def confirm(self, save: PendingSave) -> None:
        with self._lock:
            state = self._read()
            state["pending"] = [
                entry
                for entry in state["pending"]
                if entry["operation_id"] != save.operation_id
            ]
            self._write(state)
            (self.root / f"{UUID(save.operation_id).hex}.3mf").unlink(missing_ok=True)

    def enqueue_print(self, source: ProjectSource, export: Path, details: dict) -> None:
        with self._lock:
            state = self._read()
            identifier = uuid4().hex
            snapshot = self.root / f"print-{identifier}.bin"
            try:
                with export.open("rb") as original, snapshot.open("xb") as copy:
                    shutil.copyfileobj(original, copy, length=1024 * 1024)
                    copy.flush()
                    os.fsync(copy.fileno())
                state.setdefault("prints", []).append(
                    {
                        "id": identifier,
                        "source": asdict(source),
                        "details": details,
                    }
                )
                self._write(state)
            except Exception:
                snapshot.unlink(missing_ok=True)
                raise

    def pending_prints(self, server: str, account: str) -> list[PendingPrint]:
        with self._lock:
            items = []
            for entry in self._read().get("prints", []):
                source = ProjectSource(**entry["source"])
                if (source.server, source.account) == (server, account):
                    path = self.root / f"print-{UUID(entry['id']).hex}.bin"
                    items.append(PendingPrint(source, path, entry["details"]))
            return items

    def confirm_print(self, item: PendingPrint) -> None:
        with self._lock:
            state = self._read()
            state["prints"] = [
                entry
                for entry in state.get("prints", [])
                if f"print-{entry['id']}.bin" != item.path.name
            ]
            self._write(state)
            item.path.unlink(missing_ok=True)


def _project_filename(disposition: str) -> str:
    message = Message()
    message["Content-Disposition"] = disposition
    params = message.get_params(header="Content-Disposition") or []
    extended = next(
        (
            value
            for key, value in params
            if key == "filename" and isinstance(value, tuple)
        ),
        None,
    )
    name = collapse_rfc2231_value(extended) if extended else message.get_filename()
    return _safe_project_filename(name)


def _safe_project_filename(name: str | None) -> str:
    # Keep a portable leaf for both the downloaded file and the multipart header.
    if (
        not name
        or not name.lower().endswith(".3mf")
        or name.lower().endswith(".gcode.3mf")
        or len(name.encode("utf-8")) > 220
        or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name)
        or re.match(r"(?i)^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *\.", name)
    ):
        return "project.3mf"
    return name


def _save_download(response, destination: Path) -> None:
    with destination.open("xb") as out:
        try:
            shutil.copyfileobj(response, out)
        except Exception:
            out.close()
            destination.unlink(missing_ok=True)
            raise


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # API requests carry credentials and sometimes unpublished project bytes.
        return None


class ProjectClient:
    """Use the configured Vault and wait for the durable ingestion receipt."""

    def __init__(self, server: str, token: str):
        self.origin = _origin(server)
        self.server = server.rstrip("/")
        self.token = token
        self.opener = build_opener(_NoRedirects())

    def _request(self, path, *, data=None, headers=None):
        return self.opener.open(
            Request(
                self.server + path,
                data=data,
                headers={"Authorization": f"Bearer {self.token}", **(headers or {})},
            ),
            timeout=30,
        )

    def _json(self, path: str, **kwargs) -> dict:
        with self._request(path, **kwargs) as response:
            payload = json.load(response)
        if not isinstance(payload, dict):
            raise TypeError("Unexpected PrintStash response")
        return payload

    def _project_response(self, request: OpenRequest):
        history = self._json(f"/api/v1/files/{request.source_id}/project-versions")
        if (
            request.file_id != request.source_id
            and request.file_id not in history["file_ids"]
        ):
            raise ValueError("Requested file does not belong to this source project")
        return self._request(f"/api/v1/files/{request.file_id}/download")

    def download(self, request: OpenRequest, destination: Path) -> None:
        with self._project_response(request) as response:
            _save_download(response, destination)

    def download_working_copy(self, request: OpenRequest, workspace: Path) -> Path:
        with self._project_response(request) as response:
            name = _project_filename(response.headers.get("Content-Disposition", ""))
            folder = Path(tempfile.mkdtemp(prefix="project-", dir=workspace))
            destination = folder / name
            try:
                _save_download(response, destination)
            except Exception:
                folder.rmdir()
                raise
            return destination

    def upload(self, save: PendingSave) -> int:
        if _origin(save.source.server) != self.origin:
            raise ValueError("Queued project belongs to another PrintStash server")
        return self._upload_artifact(
            f"/api/v1/files/{save.source.source_id}/project-versions",
            save.path,
            _safe_project_filename(save.filename),
            "operation_id",
            save.operation_id,
        )

    def upload_print(self, item: PendingPrint) -> int:
        if _origin(item.source.server) != self.origin:
            raise ValueError("Queued print belongs to another PrintStash server")
        remote = item.details["remote_filename"].lower()
        filename = "plate.gcode.3mf" if remote.endswith(".gcode.3mf") else "plate.gcode"
        return self._upload_artifact(
            "/api/v1/ingest/orca",
            item.path,
            filename,
            "direct_print",
            json.dumps(item.details, separators=(",", ":")),
        )

    def _upload_artifact(
        self, route: str, path: Path, filename: str, field: str, value: str
    ) -> int:
        boundary = uuid4().hex
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"\r\n\r\n'
            f"{value}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: model/3mf\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode("ascii")

        with path.open("rb") as snapshot:

            def body():
                yield head
                yield from iter(lambda: snapshot.read(1024 * 1024), b"")
                yield tail

            response = self._json(
                route,
                data=body(),
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Content-Length": str(
                        len(head) + os.fstat(snapshot.fileno()).st_size + len(tail)
                    ),
                },
            )

        job_id = response.get("job_id")
        if not isinstance(job_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", job_id
        ):
            raise RuntimeError("Invalid PrintStash save receipt")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            job = self._json(f"/api/v1/jobs/{job_id}")
            if job["state"] == "completed" and job.get("completion") == "complete":
                file_id = job.get("file_id")
                if type(file_id) is int and file_id > 0:
                    return file_id
                raise RuntimeError("Invalid PrintStash file receipt")
            if job["state"] not in {"queued", "running", "interrupted"}:
                raise RuntimeError("PrintStash did not save the project")
            time.sleep(0.5)
        raise TimeoutError("PrintStash has not confirmed the save yet")
