"""One bounded plate per Unix connection. Neither side accepts a remote path."""

import hashlib
import os
import socket
import struct
from pathlib import Path

from .cli import Operation
from .files import (
    MAX_GCODE,
    MAX_PLATE,
    MAX_REPLY,
    MAX_REQUEST,
    MAX_SNAPSHOT,
    MAX_SOURCE,
    json_object,
    read_regular,
    regular,
)

_PREFIX = b"PSO1"
_LENGTH = struct.Struct("!I")
_OPERATIONS = {Operation.CATALOG: b"C", Operation.VALIDATE: b"V", Operation.SLICE: b"S"}


def _read(connection: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise ConnectionError("Incomplete adapter transfer")
        data.extend(chunk)
    return bytes(data)


def _size(connection: socket.socket, limit: int) -> int:
    size = _LENGTH.unpack(_read(connection, _LENGTH.size))[0]
    if not 0 < size <= limit:
        raise ValueError("Missing or oversized frame")
    return size


def _send_file(
    connection: socket.socket, path: Path, limit: int, *, output: bool = False
) -> int:
    with regular(path, limit, output=output) as stream:
        size = os.fstat(stream.fileno()).st_size
        connection.sendall(_LENGTH.pack(size))
        remaining = size
        while remaining:
            chunk = stream.read(min(remaining, 128 * 1024))
            if not chunk:
                raise ValueError("Truncated file")
            connection.sendall(chunk)
            remaining -= len(chunk)
    return size


def _receive_file(
    connection: socket.socket, path: Path, limit: int, *, digest: str | None = None
) -> int:
    size = _size(connection, limit)
    checksum = hashlib.sha256()
    remaining = size
    with path.open("xb") as stream:
        while remaining:
            data = _read(connection, min(remaining, 128 * 1024))
            stream.write(data)
            if digest is not None:
                checksum.update(data)
            remaining -= len(data)
    if digest is not None and checksum.hexdigest() != digest:
        raise ValueError("Incomplete or corrupt G-code transfer")
    return size


def _sources(request: bytes, work: Path) -> list[Path]:
    extras = json_object(request, "request").get("extra_sha256", [])
    if not isinstance(extras, list) or len(extras) > 15:
        raise ValueError("Expected up to sixteen STL sources")
    return [
        work / "model.stl",
        *(work / f"extra-{i + 1}.stl" for i in range(len(extras))),
    ]


def send_request(connection: socket.socket, operation: Operation, work: Path) -> None:
    connection.sendall(_PREFIX + _OPERATIONS[operation])
    if operation is Operation.CATALOG:
        return
    request = read_regular(work / "request.json", MAX_REQUEST)
    connection.sendall(_LENGTH.pack(len(request)) + request)
    remaining = MAX_PLATE
    for source in _sources(request, work):
        remaining -= _send_file(connection, source, min(remaining, MAX_SOURCE))


def receive_request(connection: socket.socket, work: Path) -> Operation:
    header = _read(connection, 5)
    operation = next(
        (key for key, tag in _OPERATIONS.items() if header == _PREFIX + tag), None
    )
    if operation is None:
        raise ValueError("Unknown adapter protocol or operation")
    if operation is Operation.CATALOG:
        return operation
    request = _read(connection, _size(connection, MAX_REQUEST))
    (work / "request.json").write_bytes(request)
    remaining = MAX_PLATE
    for source in _sources(request, work):
        remaining -= _receive_file(connection, source, min(remaining, MAX_SOURCE))
    return operation


def send_result(
    connection: socket.socket,
    operation: Operation,
    status: int,
    reply: bytes,
    work: Path,
) -> None:
    if status not in (0, 1) or not 0 < len(reply) <= MAX_REPLY:
        raise ValueError("Invalid host runner status")
    json_object(reply, "reply")
    connection.sendall(_PREFIX + bytes([status]) + _LENGTH.pack(len(reply)) + reply)
    if status == 0 and operation is Operation.SLICE:
        _send_file(connection, work / "settings.json", MAX_SNAPSHOT, output=True)
        _send_file(connection, work / "result.gcode", MAX_GCODE, output=True)
    connection.shutdown(socket.SHUT_WR)


def receive_result(
    connection: socket.socket, operation: Operation, work: Path
) -> tuple[int, bytes]:
    header = _read(connection, 5)
    if header[:4] != _PREFIX or header[4] not in (0, 1):
        raise ValueError("Invalid host response")
    status = header[4]
    reply = _read(connection, _size(connection, MAX_REPLY))
    body = json_object(reply, "receipt")
    if status == 0 and operation is Operation.SLICE:
        digest = body.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("Missing G-code digest")
        _receive_file(connection, work / "settings.json", MAX_SNAPSHOT)
        _receive_file(connection, work / "result.gcode", MAX_GCODE, digest=digest)
    if connection.recv(1):
        raise ValueError("Unexpected trailing frame")
    return status, reply
