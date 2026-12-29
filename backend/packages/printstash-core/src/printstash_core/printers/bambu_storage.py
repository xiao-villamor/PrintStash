"""The memory card of a Bambu printer over implicit FTPS."""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from ftplib import FTP, FTP_TLS, error_perm, error_temp
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .models import ProviderError

TEXT_GCODE = (".gcode", ".g", ".gco")
_PRINTS = (*TEXT_GCODE, ".3mf")
_VIDEOS = (".mp4", ".avi")
_CACHE = "cache"
_MOST_ENTRIES = 20000
_MOST_FOLDERS = 512
_BLOCK = 64 * 1024
_GOODBYE_SECONDS = 5
_CONFIRMATION_SECONDS = 90
DELETION_UNKNOWN = "bambu_file_deletion_unknown"


class CardFolder(StrEnum):
    """The folders besides the print cache that PrintStash reads."""

    ROOT = "root"
    MODELS = "models"
    TIMELAPSE = "timelapse"


@dataclass(frozen=True)
class _Place:
    path: str
    endings: tuple[str, ...]


_PLACES: Mapping[CardFolder, _Place] = MappingProxyType(
    {
        CardFolder.ROOT: _Place("", _PRINTS),
        CardFolder.MODELS: _Place("model", _PRINTS),
        CardFolder.TIMELAPSE: _Place("timelapse", _VIDEOS),
    }
)


@dataclass(frozen=True)
class CardFile:
    """One file as the printer listed it. ``listed_at`` is its own date text."""

    name: str
    size: int
    listed_at: str


@dataclass(frozen=True)
class CardDownload:
    size: int | None
    chunks: Iterator[bytes]


def ftps_error(
    detail: str, *, action_code: str, retryable: bool = False
) -> ProviderError:
    """A failed transfer. ``action_code`` is what the application shows."""
    return ProviderError(
        detail,
        # FTPS login failures are transport/authentication failures at the
        # provider seam. Keep the coarse compatibility code expected by
        # the API while retaining the precise actionable reason below.
        code=(
            "provider_transport_error"
            if action_code == "bambu_ftps_authentication_failed"
            else "provider_error"
        ),
        action_code=action_code,
        retryable=retryable,
    )


def card_component(name: str) -> bool:
    return bool(
        name
        and not name.startswith(".")
        and name.isprintable()
        and "/" not in name
        and "\\" not in name
    )


def _invalid_path() -> ProviderError:
    return ftps_error(
        "invalid_bambu_artifact_path", action_code="bambu_ftps_path_invalid"
    )


def cache_path(name: str) -> str:
    """The path of an inventory name, which may be in a folder of the cache."""
    if not all(card_component(part) for part in name.split("/")):
        raise _invalid_path()
    return f"{_CACHE}/{name}"


def folder_path(folder: CardFolder, name: str) -> str:
    """The path of a file directly in ``folder``. A name never leaves it."""
    place = _PLACES[folder]
    if not card_component(name) or not name.lower().endswith(place.endings):
        raise _invalid_path()
    return f"{place.path}/{name}" if place.path else name


class _ImplicitFTP_TLS(FTP_TLS):
    """``ftplib`` variant for Bambu's implicit-TLS port 990."""

    _prot_p: bool  # FTP_TLS tracks the negotiated PROT mode on the connection.

    def connect(
        self,
        host: str = "",
        port: int = 0,
        timeout: Any = -999,
        source_address: tuple[str, int] | None = None,
    ) -> str:
        self.host = host
        self.port = port
        if timeout != -999:  # ftplib sentinel: retain the constructor timeout
            self.timeout = timeout
        self.source_address = source_address
        self.sock = socket.create_connection(
            (host, port), self.timeout, source_address=source_address
        )
        self.af = self.sock.family
        self.sock = self.context.wrap_socket(self.sock, server_hostname=host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(
        self, cmd: str, rest: int | str | None = None
    ) -> tuple[socket.socket, int | None]:
        # Some printer firmware accepts a protected data socket only when it
        # resumes the TLS session used to authenticate the control connection.
        data, size = FTP.ntransfercmd(self, cmd, rest)
        if not self._prot_p:
            return data, size
        try:
            if not isinstance(self.sock, ssl.SSLSocket):
                raise OSError("Missing FTPS control connection")
            protected = self.context.wrap_socket(
                data, server_hostname=self.host, session=self.sock.session
            )
        except BaseException:
            data.close()
            raise
        return protected, size

    def storbinary(
        self,
        cmd: str,
        fp: Any,
        blocksize: int = _BLOCK,
        callback: Callable[[bytes], object] | None = None,
        rest: int | str | None = None,
    ) -> str:
        """Send a file, then wait longer for the answer than for one block.

        Some printers never answer the TLS goodbye of the data connection, and
        some confirm a complete file only after more than 30 seconds.
        """
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as data:
            while block := fp.read(blocksize):
                data.sendall(block)
                if callback is not None:
                    callback(block)
            if isinstance(data, ssl.SSLSocket):
                data.settimeout(_GOODBYE_SECONDS)
                with suppress(OSError):
                    data.unwrap()
        assert self.sock is not None
        self.sock.settimeout(_CONFIRMATION_SECONDS)
        try:
            return self.voidresp()
        finally:
            self.sock.settimeout(self.timeout)


def _listed(ftp: FTP_TLS, path: str) -> list[tuple[bool, CardFile]]:
    """Every named entry of one folder, each with whether it is a folder."""
    found: list[tuple[bool, CardFile]] = []

    def collect(line: str) -> None:
        if line.startswith("total ") and line[6:].isdigit():
            return
        if len(found) >= _MOST_ENTRIES:
            raise ProviderError("bambu_inventory_too_large")
        fields = line.split(maxsplit=8)
        if len(fields) != 9 or not fields[4].isascii() or not fields[4].isdigit():
            raise ProviderError("bambu_inventory_invalid_listing")
        entry = CardFile(fields[8], int(fields[4]), " ".join(fields[5:8]))
        if fields[0][0] in "d-" and card_component(entry.name):
            found.append((fields[0][0] == "d", entry))

    ftp.retrlines(f"LIST {path}" if path else "LIST", collect)
    return found


def read_cache(ftp: FTP_TLS) -> list[Mapping[str, Any]]:
    """Every print in the cache and its folders.

    LIST works on devices without the optional MLSD command. A partial scan
    must never mark files missing, so any oversized listing fails whole.
    """
    files: list[Mapping[str, Any]] = []
    folders = [""]
    entries = 0
    for folder in folders:
        listed = _listed(ftp, f"{_CACHE}/{folder}" if folder else _CACHE)
        entries += len(listed)
        if entries > _MOST_ENTRIES:
            raise ProviderError("bambu_inventory_too_large")
        for is_folder, entry in listed:
            path = f"{folder}/{entry.name}" if folder else entry.name
            if is_folder:
                if len(folders) >= _MOST_FOLDERS:
                    raise ProviderError("bambu_inventory_too_large")
                folders.append(path)
            elif entry.name.lower().endswith(_PRINTS):
                files.append({"path": path, "size": entry.size})
    return files


def read_folder(ftp: FTP_TLS, folder: CardFolder) -> list[CardFile]:
    """The prints or videos directly in ``folder``, or none when it is absent."""
    place = _PLACES[folder]
    try:
        listed = _listed(ftp, place.path)
    except error_perm as exc:
        if place.path and str(exc).startswith("550"):
            return []
        raise
    return [
        entry
        for is_folder, entry in listed
        if not is_folder and entry.name.lower().endswith(place.endings)
    ]


def delete_once(ftp: FTP_TLS, path: str) -> None:
    """Ask once. A lost answer leaves the file in doubt instead of asking again."""
    try:
        ftp.delete(path)
    except (OSError, EOFError) as exc:
        raise ProviderError(DELETION_UNKNOWN, code=DELETION_UNKNOWN) from exc


def open_download(ftp: FTP_TLS, path: str) -> CardDownload:
    """Start a transfer that the caller reads block by block.

    The connection closes with the iterator. A transfer that ends early raises,
    so a short file is never taken for a whole one.
    """
    ftp.voidcmd("TYPE I")
    size = ftp.size(path)
    data = ftp.transfercmd(f"RETR {path}")

    def chunks() -> Iterator[bytes]:
        received = 0
        try:
            while block := data.recv(_BLOCK):
                received += len(block)
                yield block
            if size is not None and received != size:
                raise ftps_error(
                    "bambu_download_size_mismatch",
                    action_code="bambu_ftps_size_mismatch",
                )
        finally:
            data.close()
            ftp.close()

    return CardDownload(size, chunks())


def _size(ftp: FTP_TLS, path: str) -> int | None:
    try:
        return ftp.size(path)
    except error_perm:
        return None


def _unconfirmed(exc: Exception) -> bool:
    """Whether the printer may hold the whole file although this failed."""
    if isinstance(exc, error_temp):
        return str(exc).startswith("426")
    return isinstance(exc, (OSError, EOFError))


def store_in_cache(
    connect: Callable[[], FTP_TLS],
    disconnect: Callable[[FTP_TLS], None],
    local_path: Path,
    name: str,
    temporary: str,
) -> None:
    """Upload under a temporary name and publish it once the size is right.

    Some firmware confirms a complete upload late, never, or with an error.
    Then the size on a new connection decides, not the missing answer.
    """
    part, final = f"{_CACHE}/{temporary}", f"{_CACHE}/{name}"
    with local_path.open("rb") as source:
        expected = local_path.stat().st_size
        ftp = connect()
        verified = False
        try:
            ftp.storbinary(f"STOR {part}", source)
            remote_size = ftp.size(part)
            if remote_size is not None and remote_size != expected:
                raise ftps_error(
                    "bambu_upload_size_mismatch",
                    action_code="bambu_ftps_size_mismatch",
                )
            verified = True
            ftp.rename(part, final)
            return
        except Exception as exc:
            if not _unconfirmed(exc):
                raise
            failure = exc
        finally:
            disconnect(ftp)
    try:
        ftp = connect()
    except OSError, EOFError:
        raise failure from None
    try:
        if _size(ftp, part) == expected:
            ftp.rename(part, final)
        elif not verified or _size(ftp, final) != expected:
            raise failure
    finally:
        disconnect(ftp)
