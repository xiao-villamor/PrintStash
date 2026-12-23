"""Ways a real backup archive goes bad, applied to the bytes of an intact one.

Verification, upload, adoption and restore must refuse the same archives, so the
service, router and audit tests draw every damaged copy from this one catalogue.
Unlisted damage leaves no readable manifest, so such a backup is never offered.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import sqlite3
import tarfile
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from app.db.models import OwnedStorageObject, StorageObjectState
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_ownership import replace_owned_bytes

if TYPE_CHECKING:
    from tests.integration._backup_harness import BackupEnv

Member = tuple[tarfile.TarInfo, bytes]
Damage = Callable[[bytes], bytes]


def unpack(payload: bytes) -> list[Member]:
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        members = []
        for info in archive.getmembers():
            source = archive.extractfile(info)
            assert source is not None
            members.append((info, source.read()))
        return members


def pack(members: list[Member]) -> bytes:
    output = io.BytesIO()
    with (
        gzip.GzipFile(fileobj=output, mode="wb") as compressed,
        tarfile.open(fileobj=compressed, mode="w:") as archive,
    ):
        for info, content in members:
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return output.getvalue()


def manifest_of(payload: bytes) -> dict:
    return json.loads(
        next(body for info, body in unpack(payload) if info.name == "manifest.json")
    )


def _bad_checksum(payload: bytes) -> bytes:
    """Flip one byte of the CRC-32 the gzip trailer opens with."""
    damaged = bytearray(payload)
    damaged[-8] ^= 0xFF
    return bytes(damaged)


def _first_block(payload: bytes) -> tuple[bytes, int, bytes]:
    """Split a gzip stream around the byte that opens its first deflate block.

    Its lowest bit marks the last block and the next two give the block's type.
    Flipping any later byte near the start damages the block's code table, which
    depends on the content: about one archive in sixty keeps a readable manifest.
    """
    assert payload[3] == 0, "an optional gzip header field moves the first block"
    return payload[:10], payload[10], payload[11:]


def _flipped_start(payload: bytes) -> bytes:
    """Give the first block the type deflate reserves, so nothing can be read."""
    header, opening, rest = _first_block(payload)
    return header + bytes([opening | 0b110]) + rest


def _flipped_final_block(payload: bytes) -> bytes:
    """Flip the last-block mark: the manifest reads well, the rest does not."""
    header, opening, rest = _first_block(payload)
    return header + bytes([opening ^ 0b1]) + rest


def _invalid_deflate(payload: bytes) -> bytes:
    """Replace the second half with a block type deflate does not define."""
    content = gzip.decompress(payload)
    stream = zlib.compressobj(wbits=31)
    head = stream.compress(content[: len(content) // 2])
    return head + stream.flush(zlib.Z_FULL_FLUSH) + b"\x07" + b"\x00" * 64


def _hidden_tar_member(payload: bytes) -> bytes:
    """Bytes after the tar's end marker, inside a gzip stream that checks out."""
    return gzip.compress(gzip.decompress(payload) + b"not declared anywhere")


def _wrong_database(payload: bytes) -> bytes:
    """Rewrite a value inside the database, which stays a sound SQLite file."""
    members = unpack(payload)
    with tempfile.TemporaryDirectory() as scratch:
        database = Path(scratch) / "db.sqlite3"
        for index, (info, content) in enumerate(members):
            if info.name != "db.sqlite3":
                continue
            database.write_bytes(content)
            connection = sqlite3.connect(database)
            with connection:
                connection.execute("PRAGMA user_version = 4242")
            connection.close()
            members[index] = (info, database.read_bytes())
    return pack(members)


def _with_manifest(members: list[Member], manifest: dict) -> bytes:
    return pack(
        [
            (
                info,
                json.dumps(manifest).encode() if info.name == "manifest.json" else body,
            )
            for info, body in members
        ]
    )


def declaring_database(payload: bytes, declared: object) -> bytes:
    """The same archive with another statement about its database."""
    return _with_manifest(
        unpack(payload), manifest_of(payload) | {"database": declared}
    )


def undeclared_database(payload: bytes) -> bytes:
    """What 0.17.1 wrote: a version 3 manifest that says nothing of its database."""
    manifest = manifest_of(payload)
    del manifest["database"]
    return _with_manifest(unpack(payload), manifest)


def broken_telemetry(payload: bytes) -> bytes:
    """Declare a telemetry ledger the archive does not carry."""
    manifest = manifest_of(payload) | {"analytics_telemetry": {}}
    return _with_manifest(unpack(payload), manifest)


def altered(payload: bytes) -> bytes:
    """Another intact archive: only a receipt can tell it from the original."""
    changed = _wrong_database(payload)
    database = next(body for info, body in unpack(changed) if info.name == "db.sqlite3")
    return declaring_database(
        changed,
        {"size": len(database), "sha256": hashlib.sha256(database).hexdigest()},
    )


def _first_blob(members: list[Member]) -> int:
    return next(
        index
        for index, (info, _content) in enumerate(members)
        if info.name.startswith("files/")
    )


def _unexpected_member(payload: bytes) -> bytes:
    return pack([*unpack(payload), (tarfile.TarInfo("notes.txt"), b"undeclared")])


def _duplicate_member(payload: bytes) -> bytes:
    members = unpack(payload)
    info, content = members[_first_blob(members)]
    return pack([*members, (tarfile.TarInfo(info.name), content)])


def _missing_member(payload: bytes) -> bytes:
    members = unpack(payload)
    del members[_first_blob(members)]
    return pack(members)


def _wrong_size(payload: bytes) -> bytes:
    members = unpack(payload)
    index = _first_blob(members)
    info, content = members[index]
    members[index] = (info, content + b"!")
    return pack(members)


def _wrong_hash(payload: bytes) -> bytes:
    members = unpack(payload)
    index = _first_blob(members)
    info, content = members[index]
    members[index] = (info, bytes([content[0] ^ 0xFF]) + content[1:])
    return pack(members)


def _invalid_header(payload: bytes) -> bytes:
    """A PAX record whose number is not one: ``tarfile`` raises ``ValueError``."""
    members = unpack(payload)
    members[_first_blob(members)][0].pax_headers = {"GNU.sparse.realsize": "abc"}
    return pack(members)


def _header_chain(payload: bytes) -> bytes:
    """More consecutive extended headers than ``tarfile`` can recurse through."""
    content = gzip.decompress(payload)
    members = unpack(payload)
    record = b"13 comment=x\n"
    header = tarfile.TarInfo("extended")
    header.type, header.size = tarfile.XHDTYPE, len(record)
    block = header.tobuf(tarfile.USTAR_FORMAT) + record.ljust(512, b"\0")
    start = members[_first_blob(members)][0].offset
    return gzip.compress(content[:start] + block * 1000 + content[start:])


def _nested_manifest(payload: bytes) -> bytes:
    """JSON nested past the parser's limit: a ``RecursionError``."""
    return pack(
        [
            (info, b"[" * 200_000 if info.name == "manifest.json" else content)
            for info, content in unpack(payload)
        ]
    )


CONTAINER_DAMAGE: dict[str, Damage] = {
    "bad-crc": _bad_checksum,
    "flipped-final-block": _flipped_final_block,
    "truncated-half": lambda payload: payload[: len(payload) // 2],
    "truncated-trailer": lambda payload: payload[:-4],
    "invalid-deflate": _invalid_deflate,
    "bytes-after-gzip": lambda payload: payload + b"trailing garbage",
    "second-archive": lambda payload: payload + payload,
    "bytes-after-tar": _hidden_tar_member,
}

MEMBER_DAMAGE: dict[str, Damage] = {
    "invalid-header": _invalid_header,
    "header-chain": _header_chain,
    "unexpected-member": _unexpected_member,
    "duplicate-member": _duplicate_member,
    "missing-member": _missing_member,
    "wrong-size": _wrong_size,
    "wrong-hash": _wrong_hash,
    "wrong-database": _wrong_database,
}

LISTED_DAMAGE = CONTAINER_DAMAGE | MEMBER_DAMAGE

UNLISTED_DAMAGE: dict[str, Damage] = {
    "empty": lambda _payload: b"",
    "not-gzip": lambda _payload: b"PK" + bytes(512),
    "truncated-start": lambda payload: payload[:200],
    "flipped-start": _flipped_start,
    "nested-manifest": _nested_manifest,
}

DAMAGE = LISTED_DAMAGE | UNLISTED_DAMAGE


CONTRADICTED_DATABASE: dict[str, Damage] = {
    "replaced-database": _wrong_database,
    "malformed-declaration": lambda payload: declaring_database(payload, "intact"),
}


def own_damaged_copy(env: BackupEnv, archive: Path, payload: bytes) -> None:
    """Make ``payload`` the archive its receipt vouches for.

    Refreshing the receipt leaves the archive's own evidence as the only thing
    that can refuse it.
    """
    with env.new_session() as session:
        replace_owned_bytes(
            session,
            LocalStorageBackend(),
            str(archive),
            payload,
            object_kind="backup",
        )
        session.commit()


def live_receipts(env: BackupEnv) -> set[tuple[str, str | None]]:
    """Every receipt that still authorizes an object, with the digest it proves."""
    from sqlmodel import select

    with env.new_session() as session:
        return {
            (row.key, row.sha256)
            for row in session.exec(
                select(OwnedStorageObject).where(
                    OwnedStorageObject.state != StorageObjectState.RETIRING
                )
            ).all()
        }
