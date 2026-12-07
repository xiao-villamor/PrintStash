"""Track editable Orca project saves without depending on the Orca runtime."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit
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

    def enqueue(self, previous_path: Path, saved_path: Path) -> PendingSave | None:
        """Snapshot a save whose open document was already linked."""
        with self._lock:
            state = self._read()
            entry = state["paths"].get(str(previous_path.resolve()))
            if entry is None:
                return None
            source = ProjectSource(**entry["source"])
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
