"""Talk to one PrintStash server with the standard library.

``http.client`` is used directly because OrcaSlicer then asks for one permission
per host. ``urllib`` would make it ask again for every address on that host.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

_TIMEOUT = 20
_CHUNK = 256 * 1024
_LONGEST_REPLY = 1024 * 1024
KEY_ACCESS = "library_upload"
_OPENED_BY_ORCA = frozenset({"stl", "3mf", "obj", "step"})
_MOST_PARTS = 20
"""How many parts the server answers for in one question."""


class Problem(StrEnum):
    """Why something did not work, in the terms the page explains it."""

    ADDRESS_INVALID = "address_invalid"
    ADDRESS_MOVED = "address_moved"
    CERTIFICATE = "certificate"
    UNREACHABLE = "unreachable"
    NOT_PRINTSTASH = "not_printstash"
    TOO_OLD = "too_old"
    SIGN_IN_REFUSED = "sign_in_refused"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    KEY_REFUSED = "key_refused"
    PERMISSION = "permission"
    TOO_LARGE = "too_large"
    REFUSED = "refused"
    IMPORT_FAILED = "import_failed"
    FILE_MISSING = "file_missing"
    NOT_STORED = "not_stored"
    GONE = "gone"
    NOT_OPENED = "not_opened"
    NOT_ALLOWED = "not_allowed"


_TEMPORARY = frozenset({Problem.UNREACHABLE, Problem.TOO_MANY_ATTEMPTS})


class ServerError(Exception):
    def __init__(self, problem: Problem, detail: str = "") -> None:
        super().__init__(problem.value)
        self.problem = problem
        self.detail = detail

    @property
    def temporary(self) -> bool:
        return self.problem in _TEMPORARY


@dataclass(frozen=True)
class Address:
    scheme: str
    host: str
    port: int | None
    path: str

    def __str__(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        port = "" if self.port is None else f":{self.port}"
        return f"{self.scheme}://{host}{port}{self.path}"


def _is_local(host: str) -> bool:
    try:
        return ip_address(host).is_private
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home.arpa"))


def parse_address(text: str) -> Address:
    """Read what a person types or pastes, with or without the scheme."""
    text = text.strip()
    explicit = re.match(r"[a-z][a-z0-9+.-]*://", text, re.IGNORECASE)
    try:
        parts = urlsplit(text if explicit else f"//{text}")
        host, port = parts.hostname, parts.port
    except ValueError as error:
        raise ServerError(Problem.ADDRESS_INVALID) from error
    scheme = parts.scheme or ("http" if host and (port or _is_local(host)) else "https")
    if (
        scheme not in {"http", "https"}
        or not host
        or re.search(r"\s", host)
        or "@" in parts.netloc
        or parts.query
    ):
        raise ServerError(Problem.ADDRESS_INVALID)
    path = parts.path.rstrip("/").removesuffix("/slicer").rstrip("/")
    return Address(scheme, host, port, path)


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    location: str

    def json(self) -> dict[str, object]:
        try:
            value = json.loads(self.body)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class ImportJob:
    finished: bool
    model_id: int | None
    file_id: int | None = None


@dataclass(frozen=True)
class Upload:
    """One G-code file and what PrintStash should know about it."""

    file: Path
    name: str
    collection: str = ""
    sources: tuple[dict[str, object], ...] = ()
    label: str = ""
    notes: str = ""


@dataclass(frozen=True)
class FoundModel:
    id: int
    name: str
    collection: str
    thumbnail: str
    gcodes: int


@dataclass(frozen=True)
class SourceFile:
    id: int
    name: str
    size: int


@dataclass(frozen=True)
class Collection:
    path: str
    label: str


class Server:
    """One server and, once signed in, the key it gave this OrcaSlicer."""

    def __init__(self, address: Address, key: str = "") -> None:
        self.address = address
        self._key = key
        self._open: HTTPConnection | None = None

    def close(self) -> None:
        """Drop a request that is running in another thread."""
        connection = self._open
        if connection is not None and connection.sock is not None:
            try:
                connection.sock.shutdown(2)
            except OSError:
                pass

    def _connection(self) -> HTTPConnection:
        kind = HTTPSConnection if self.address.scheme == "https" else HTTPConnection
        return kind(self.address.host, self.address.port, timeout=_TIMEOUT)

    @contextmanager
    def _exchange(
        self,
        method: str,
        path: str,
        *,
        body: bytes | Iterator[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Iterator[HTTPResponse]:
        connection = self._connection()
        self._open = connection
        try:
            connection.request(
                method,
                self.address.path + path,
                body=body,
                headers={"Accept": "application/json", **(headers or {})},
            )
            yield connection.getresponse()
        except ssl.SSLCertVerificationError as error:
            raise ServerError(Problem.CERTIFICATE) from error
        except PermissionError as error:
            if error.errno is None:
                raise ServerError(Problem.PERMISSION) from error
            raise ServerError(Problem.UNREACHABLE) from error
        except (OSError, HTTPException, UnicodeError) as error:
            raise ServerError(Problem.UNREACHABLE) from error
        finally:
            self._open = None
            connection.close()

    def _send(
        self,
        method: str,
        path: str,
        *,
        body: bytes | Iterator[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        with self._exchange(method, path, body=body, headers=headers) as response:
            return Reply(
                response.status,
                response.read(_LONGEST_REPLY),
                response.getheader("Location", ""),
            )

    def _call(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        token: str = "",
    ) -> Reply:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        return self._send(method, path, body=body, headers=headers)

    def find(self) -> Server:
        """This server at the address it answers on, once it proves to be PrintStash."""
        path = "/api/v1/auth/providers"
        reply = self._call("GET", path)
        if reply.status in {301, 302, 307, 308}:
            moved = reply.location.removesuffix(path)
            try:
                address = parse_address(moved)
            except ServerError:
                raise ServerError(Problem.NOT_PRINTSTASH) from None
            if address.host != self.address.host or not moved.startswith("http"):
                raise ServerError(Problem.ADDRESS_MOVED, moved)
            found = Server(address, self._key)
            reply = found._call("GET", path)
        else:
            found = self
        if reply.status in {502, 503, 504}:
            raise ServerError(Problem.UNREACHABLE)
        if reply.status != 200 or "oidc_enabled" not in reply.json():
            raise ServerError(Problem.NOT_PRINTSTASH)
        return found

    def sign_in(self, username: str, password: str, key_name: str) -> str:
        """Trade the password for a key that can only read and upload."""
        login = self._call(
            "POST",
            "/api/v1/auth/login",
            {"username": username, "password": password},
        )
        if login.status == 429:
            raise ServerError(Problem.TOO_MANY_ATTEMPTS)
        if login.status >= 500:
            raise ServerError(Problem.UNREACHABLE)
        token = login.json().get("access_token")
        if login.status != 200 or not isinstance(token, str):
            raise ServerError(Problem.SIGN_IN_REFUSED)
        created = self._call(
            "POST",
            "/api/v1/auth/api-keys",
            {"name": key_name, "access": KEY_ACCESS},
            token,
        )
        key = created.json().get("api_key")
        if created.status == 422:
            raise ServerError(Problem.TOO_OLD)
        if created.status >= 500:
            raise ServerError(Problem.UNREACHABLE)
        if created.status != 200 or not isinstance(key, str):
            raise ServerError(Problem.REFUSED)
        return key

    def check_key(self) -> None:
        reply = self._send(
            "GET", "/slicer/api/version", headers={"X-Api-Key": self._key}
        )
        if reply.status in {401, 403}:
            raise ServerError(Problem.KEY_REFUSED)
        if reply.status == 429:
            raise ServerError(Problem.TOO_MANY_ATTEMPTS)
        if reply.status >= 500:
            raise ServerError(Problem.UNREACHABLE)
        if reply.status != 200 or "PrintStash" not in str(reply.json().get("text")):
            raise ServerError(Problem.TOO_OLD)

    def collections(self, query: str) -> list[Collection]:
        """The Collections this user can add files to."""
        search = urlencode({"q": query[:128], "min_role": "edit", "limit": 20})
        reply = self._call(
            "GET", f"/api/v1/collections/search?{search}", token=self._key
        )
        items = reply.json().get("items")
        if reply.status != 200 or not isinstance(items, list):
            raise ServerError(Problem.REFUSED)
        return [
            Collection(item["path"], str(item.get("display_path") or item["path"]))
            for item in items
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        ]

    def _read(self, path: str) -> dict[str, object]:
        """A read of the library with the key, or the reason it did not work."""
        reply = self._call("GET", path, token=self._key)
        if reply.status == 200:
            return reply.json()
        raise _read_refusal(reply)

    def models(self, query: str, limit: int) -> tuple[list[FoundModel], int]:
        """The newest Models, or the ones that match, and how many there are."""
        search = {"limit": limit, "sort": "relevance" if query else "date-desc"}
        if query:
            search["q"] = query[:128]
        page = self._read(f"/api/v1/models/page?{urlencode(search)}")
        items, total = page.get("items"), page.get("total")
        if not isinstance(items, list) or not isinstance(total, int):
            raise ServerError(Problem.TOO_OLD)
        return [
            FoundModel(
                id=item["id"],
                name=str(item["name"]),
                collection=str(item.get("collection_label") or ""),
                thumbnail=str(item.get("thumbnail_url") or ""),
                gcodes=int(item.get("gcode_file_count") or 0),
            )
            for item in items
        ], total

    def thumbnail(self, url: str) -> bytes:
        """The picture of a Model; nothing when it has none to show."""
        if not url.startswith("/api/v1/"):
            return b""
        reply = self._call("GET", url, token=self._key)
        return reply.body if reply.status == 200 else b""

    def sources(self, model_id: int) -> list[SourceFile]:
        """The files of the Model's current design that OrcaSlicer can open."""
        model = self._read(f"/api/v1/models/{model_id}")
        files = model.get("files")
        if not isinstance(files, list):
            raise ServerError(Problem.TOO_OLD)
        current = model.get("active_design_version_id")
        return [
            SourceFile(file["id"], file["original_filename"], file["size_bytes"])
            for file in files
            if file.get("file_type") in _OPENED_BY_ORCA
            and current in {None, file.get("design_version_id")}
        ]

    def history(self, file_ids: list[int], names: list[str]) -> list[dict[str, object]]:
        """What is known about the parts on the plate, in the server's own terms."""
        asked = [("file_id", str(value)) for value in file_ids]
        asked += [("name", name) for name in names]
        parts: list[dict[str, object]] = []
        for start in range(0, len(asked), _MOST_PARTS):
            query = urlencode(asked[start : start + _MOST_PARTS])
            found = self._read(f"/api/v1/plate-history?{query}").get("parts")
            if not isinstance(found, list):
                raise ServerError(Problem.TOO_OLD)
            parts += found
        return parts

    def download(self, path: str, target: Path) -> None:
        """Write a file of the library to *target*, complete or not at all."""
        target.parent.mkdir(parents=True, exist_ok=True)
        draft = target.with_name(f"{target.name}.part")
        headers = {
            "Authorization": f"Bearer {self._key}",
            "X-PrintStash-Delivery": "proxy",
        }
        try:
            with (
                self._exchange("GET", path, headers=headers) as response,
                draft.open("wb") as file,
            ):
                if response.status != 200:
                    raise _read_refusal(
                        Reply(response.status, response.read(_LONGEST_REPLY), "")
                    )
                shutil.copyfileobj(response, file, _CHUNK)
                if response.length:
                    raise ServerError(Problem.UNREACHABLE)
            os.replace(draft, target)
        finally:
            draft.unlink(missing_ok=True)

    def upload(self, upload: Upload, progress: Callable[[float], None]) -> str:
        """Send one G-code file and return the Job that files it."""
        fields = {
            "path": upload.collection,
            "print": "false",
            "sources": json.dumps(upload.sources) if upload.sources else "",
            "revision_label": upload.label,
            "revision_notes": upload.notes,
        }
        reply = self._send_file(
            "POST",
            "/slicer/api/files/local",
            upload.file,
            upload.name,
            {
                name: value
                for name, value in fields.items()
                if value or name in {"path", "print"}
            },
            progress,
        )
        if reply.status == 201:
            told = reply.json().get("printstash")
            job = told.get("job_id") if isinstance(told, dict) else None
            if isinstance(job, str):
                return job
        raise _upload_refusal(reply)

    def keep_project(self, file_id: int, project: Path) -> None:
        """Store the project next to the G-code it was sliced into."""
        reply = self._send_file(
            "PUT",
            f"/api/v1/files/{file_id}/project",
            project,
            "project.3mf",
            {},
            lambda _: None,
        )
        if reply.status != 200:
            raise _upload_refusal(reply)

    def _send_file(
        self,
        method: str,
        path: str,
        file: Path,
        name: str,
        fields: dict[str, str],
        progress: Callable[[float], None],
    ) -> Reply:
        boundary = uuid.uuid4().hex
        head = b"".join(
            _field(boundary, field, value) for field, value in fields.items()
        ) + _file_header(boundary, name)
        tail = f"\r\n--{boundary}--\r\n".encode()
        try:
            size = file.stat().st_size
        except OSError as error:
            raise ServerError(Problem.FILE_MISSING) from error

        def body() -> Iterator[bytes]:
            yield head
            sent = 0
            with file.open("rb") as source:
                while chunk := source.read(_CHUNK):
                    yield chunk
                    sent += len(chunk)
                    progress(sent / size)
            yield tail

        return self._send(
            method,
            path,
            body=body(),
            headers={
                "Authorization": f"Bearer {self._key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(head) + size + len(tail)),
            },
        )

    def job(self, job_id: str) -> ImportJob:
        reply = self._call(
            "GET", f"/api/v1/jobs/{quote(job_id, safe='')}", token=self._key
        )
        if reply.status in {401, 403}:
            raise ServerError(Problem.KEY_REFUSED)
        if reply.status == 404:
            raise ServerError(Problem.IMPORT_FAILED)
        if reply.status != 200:
            raise ServerError(Problem.UNREACHABLE)
        job = reply.json()
        if job.get("state") in {"failed", "cancelled"}:
            raise ServerError(Problem.IMPORT_FAILED)
        model_id, file_id = job.get("model_id"), job.get("file_id")
        return ImportJob(
            finished=job.get("state") == "completed",
            model_id=model_id if isinstance(model_id, int) else None,
            file_id=file_id if isinstance(file_id, int) else None,
        )


def _field(boundary: str, name: str, value: str) -> bytes:
    return (
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
        f"{value}\r\n"
    ).encode()


def _file_header(boundary: str, name: str) -> bytes:
    safe = re.sub(r"[\r\n]", " ", name).replace("\\", "_").replace('"', "%22")
    return (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{safe}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    ).encode()


def _read_refusal(reply: Reply) -> ServerError:
    if reply.status in {401, 403}:
        return ServerError(Problem.KEY_REFUSED)
    if reply.status == 429:
        return ServerError(Problem.TOO_MANY_ATTEMPTS)
    if reply.status in {404, 410}:
        unknown_route = reply.json().get("detail") == "Not Found"
        return ServerError(Problem.TOO_OLD if unknown_route else Problem.GONE)
    return ServerError(Problem.UNREACHABLE)


def _upload_refusal(reply: Reply) -> ServerError:
    if reply.status in {401, 403}:
        return ServerError(Problem.KEY_REFUSED)
    if reply.status == 413:
        return ServerError(Problem.TOO_LARGE)
    if reply.status == 429:
        return ServerError(Problem.TOO_MANY_ATTEMPTS)
    if reply.status >= 500:
        return ServerError(Problem.UNREACHABLE)
    text = reply.body.decode(errors="replace").strip()
    readable = text if len(text) <= 200 and not text.startswith(("<", "{")) else ""
    return ServerError(Problem.REFUSED, readable)
