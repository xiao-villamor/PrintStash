"""Deleting or replacing a stored object without ever unlinking the wrong one.

POSIX has no unlink-if-the-inode-still-matches primitive. Checking that a path is the
object we own and *then* unlinking it leaves a window where the path can be replaced, and
what gets deleted is somebody else's file — a newly mounted library, a file another process
just published. The consequence is not a failed request; it is a user's model gone.

So a delete never unlinks the destination. It renames the current inode into a random
same-directory quarantine — atomic, and non-destructive because the only thing it can
overwrite is an empty placeholder this operation just created — then re-proves ownership of
the *moved* inode. Only that moved inode is ever eligible for deletion.

If the second proof fails, the path changed under us. The quarantined inode is put back
with a hard link that **refuses to replace** whatever now occupies the destination, so both
files survive and the operation aborts rather than guessing.

A replacement is the same dance plus a no-replace publication of the new bytes. If that
loses the race, the new object *and* the old quarantined one both survive: it is always
better to leave two files for an operator than to delete one that mattered.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path

import pytest

from app.modules.storage.storage_backend import local as storage_local
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageCollisionError,
    local_generation_token,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend
from tests._env import use_local_storage


@pytest.fixture
def backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalStorageBackend:
    # The local adapter intentionally refuses markerless roots.  Use the shared
    # environment helper so these direct ownership tests model an enrolled vault
    # rather than bypassing the same durable binding required in production.
    use_local_storage(tmp_path)
    return LocalStorageBackend()


@pytest.fixture
def owned(backend: LocalStorageBackend):
    made = {"n": 0}

    def build(data: bytes = b"payload") -> CreationReceipt:
        made["n"] += 1
        key = backend.blob_key("quarantine", made["n"], "object.bin")
        return backend.create_bytes(data, key)

    return build


def _recorded_under_another_device(
    receipt: CreationReceipt, data: bytes
) -> CreationReceipt:
    """The receipt this object got when its volume had another device number."""
    assert receipt.device is not None
    assert receipt.inode is not None
    assert receipt.ctime_ns is not None
    device = receipt.device + 1
    token = local_generation_token(
        hashlib.sha256(data).hexdigest(),
        device,
        receipt.inode,
        receipt.ctime_ns,
        receipt.size,
    )
    return replace(receipt, device=device, token=token)


class TestCreationMatches:
    def test_proves_the_object_it_just_created(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        assert backend.creation_matches(owned()) is True

    def test_proves_an_unchanged_object_after_its_volume_is_renumbered(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        recorded = _recorded_under_another_device(receipt, b"payload")

        assert backend.creation_matches(recorded) is True

    @pytest.mark.parametrize("change", ["inode", "content"])
    def test_refuses_another_object_on_a_renumbered_volume(
        self,
        backend: LocalStorageBackend,
        owned,
        monkeypatch: pytest.MonkeyPatch,
        change: str,
    ) -> None:
        receipt = owned()
        recorded = _recorded_under_another_device(receipt, b"payload")
        path = Path(receipt.key)
        if change == "inode":
            other = path.with_suffix(".other")
            other.write_bytes(b"payload")
            other.replace(path)
        else:
            path.write_bytes(b"PAYLOAD")
        _set_ctime(monkeypatch, path, receipt.ctime_ns)

        assert backend.creation_matches(recorded) is False

    def test_removes_an_unchanged_object_from_a_renumbered_volume(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = _recorded_under_another_device(owned(), b"payload")

        assert backend.rollback_create(receipt) is True

        assert not Path(receipt.key).exists()

    def test_refuses_a_receipt_from_another_backend(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        # An S3 receipt executed against local disk would name completely
        # different bytes at the same key.
        assert (
            backend.creation_matches(
                CreationReceipt(**{**receipt.__dict__, "backend": "s3"})
            )
            is False
        )

    def test_refuses_an_object_that_is_gone(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        Path(receipt.key).unlink()

        assert backend.creation_matches(receipt) is False

    def test_refuses_a_replacement_at_the_same_path(
        self, backend: LocalStorageBackend, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        receipt = owned()
        path = Path(receipt.key)
        replacement = path.with_suffix(".other")
        replacement.write_bytes(b"payload")
        replacement.replace(path)
        _set_ctime(monkeypatch, path, receipt.ctime_ns)

        assert path.stat().st_ino != receipt.inode
        assert backend.creation_matches(receipt) is False

    def test_refuses_an_object_whose_size_changed(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        Path(receipt.key).write_bytes(b"payload and more")

        assert backend.creation_matches(receipt) is False

    def test_refuses_a_key_outside_the_root_it_was_recorded_under(
        self, backend: LocalStorageBackend, owned, tmp_path: Path
    ) -> None:
        receipt = owned()

        # The vault may be re-pointed between a write and a delete; a key whose
        # current root is not the recorded one is not ours to touch.
        assert (
            backend.creation_matches(
                CreationReceipt(
                    **{**receipt.__dict__, "namespace": "external:/somewhere/else"}
                )
            )
            is False
        )


class TestRollbackCreate:
    def test_removes_the_object_it_owns(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        assert backend.rollback_create(receipt) is True
        assert not Path(receipt.key).exists()

    def test_reports_nothing_removed_when_the_object_is_gone(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        Path(receipt.key).unlink()

        assert backend.rollback_create(receipt) is False

    def test_leaves_a_replacement_alone(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        path = Path(receipt.key)
        path.unlink()
        path.write_bytes(b"somebody else's bytes")

        # The rollback must not delete a file it cannot prove it wrote.
        assert backend.rollback_create(receipt) is False
        assert path.read_bytes() == b"somebody else's bytes"

    def test_leaves_no_quarantine_behind_when_it_declines(
        self, backend: LocalStorageBackend, owned, tmp_path: Path
    ) -> None:
        receipt = owned()
        path = Path(receipt.key)
        path.unlink()
        path.write_bytes(b"somebody else's bytes")

        backend.rollback_create(receipt)

        assert not any(
            entry.name.startswith(".printstash-quarantine-")
            for entry in path.parent.iterdir()
        )


class TestQuarantineOwned:
    def test_hands_back_the_moved_inode(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        quarantine = backend._quarantine_owned(receipt)

        assert quarantine is not None
        assert quarantine.read_bytes() == b"payload"
        assert not Path(receipt.key).exists()

    def test_declines_an_object_it_cannot_prove(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        Path(receipt.key).unlink()

        assert backend._quarantine_owned(receipt) is None

    def test_puts_the_inode_back_when_the_second_proof_fails(
        self, backend: LocalStorageBackend, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        receipt = owned()
        path = Path(receipt.key)
        rename = os.replace

        def race(src, dest):
            replacement = path.with_suffix(".other")
            replacement.write_bytes(b"payload")
            rename(replacement, path)
            rename(src, dest)

        monkeypatch.setattr(os, "replace", race)
        assert backend._quarantine_owned(receipt) is None
        assert path.stat().st_ino != receipt.inode
        assert path.read_bytes() == b"payload"

    def test_raises_when_the_destination_was_taken_while_quarantined(
        self, backend: LocalStorageBackend, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        receipt = owned()
        path = Path(receipt.key)
        rename = os.replace

        def race(src, dest):
            rename(src, dest)
            Path(dest).write_bytes(b"changed")
            path.write_bytes(b"claimed by somebody else")

        monkeypatch.setattr(os, "replace", race)

        # Both files survive and the caller is told, rather than one being lost.
        with pytest.raises(StorageCollisionError):
            backend._quarantine_owned(receipt)
        assert path.read_bytes() == b"claimed by somebody else"
        [saved] = path.parent.glob(".printstash-quarantine-*")
        assert saved.read_bytes() == b"changed"


class TestReplaceBytes:
    def test_publishes_the_new_bytes(self, backend: LocalStorageBackend, owned) -> None:
        receipt = owned()

        replacement = backend.replace_bytes(b"new bytes", receipt)

        assert Path(replacement.key).read_bytes() == b"new bytes"

    def test_gives_the_replacement_its_own_receipt(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        replacement = backend.replace_bytes(b"new bytes", receipt)

        # A new inode needs a new proof; reusing the old one would authorise a
        # delete of bytes that are no longer there.
        assert replacement.token != receipt.token
        assert backend.creation_matches(replacement) is True

    def test_leaves_no_quarantine_behind(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()

        backend.replace_bytes(b"new bytes", receipt)

        assert not any(
            entry.name.startswith(".printstash-quarantine-")
            for entry in Path(receipt.key).parent.iterdir()
        )

    def test_refuses_to_replace_an_object_it_cannot_prove(
        self, backend: LocalStorageBackend, owned
    ) -> None:
        receipt = owned()
        Path(receipt.key).unlink()

        with pytest.raises(StorageCollisionError):
            backend.replace_bytes(b"new bytes", receipt)


class TestVerifyDestructiveAccess:
    def test_accepts_a_writable_root(self, backend: LocalStorageBackend, owned) -> None:
        receipt = owned()

        backend.verify_destructive_access([receipt.key])

    def test_probes_every_distinct_parent(
        self, backend: LocalStorageBackend, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = owned()
        second = owned()
        probed: list[str] = []
        real_mkstemp = storage_local.tempfile.mkstemp

        def recording_mkstemp(*args: object, **kwargs: object):
            probed.append(str(kwargs.get("dir")))
            return real_mkstemp(*args, **kwargs)

        monkeypatch.setattr(storage_local.tempfile, "mkstemp", recording_mkstemp)

        backend.verify_destructive_access([first.key, second.key])

        # Nested ACLs and read-only submounts can differ beneath one configured
        # root, so each distinct parent is probed rather than the root alone.
        assert len(set(probed)) == len(
            {str(Path(first.key).parent), str(Path(second.key).parent)}
        )

    def test_refuses_a_root_it_cannot_write_to(
        self, backend: LocalStorageBackend, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        receipt = owned()

        def read_only(*_args: object, **_kwargs: object):
            raise PermissionError("read-only file system")

        monkeypatch.setattr(storage_local.tempfile, "mkstemp", read_only)

        # Checked before the first delete: a read-only mount must abort the whole
        # purge rather than fail halfway through it.
        with pytest.raises(PermissionError):
            backend.verify_destructive_access([receipt.key])

    def test_falls_back_to_the_unsupported_probe_for_a_remote_key(
        self, backend: LocalStorageBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backend, "direct_path", lambda _key: None)

        # A backend with no local path cannot prove delete capability this way,
        # and says so rather than reporting success it has not established.
        with pytest.raises(NotImplementedError):
            backend.verify_destructive_access(["some/remote/key.bin"])


def _set_ctime(monkeypatch, path, ctime_ns):
    target = path.stat()

    def fixed(stat):
        def read(*args, **kwargs):
            result = stat(*args, **kwargs)
            if (result.st_dev, result.st_ino) == (target.st_dev, target.st_ino):
                return os.stat_result(result, {"st_ctime_ns": ctime_ns})
            return result

        return read

    monkeypatch.setattr(os, "stat", fixed(os.stat))
    monkeypatch.setattr(os, "fstat", fixed(os.fstat))


class TestContentProof:
    @pytest.mark.parametrize("operation", ["match", "rollback", "replace"])
    @pytest.mark.parametrize("origin", ["create", "adopt", "move", "replace", "legacy"])
    def test_preserves_rewritten_bytes_with_identical_metadata(
        self, backend, tmp_path, monkeypatch, origin, operation
    ):
        key = backend.blob_key("proof", 1, "same.bin")
        path = Path(key)
        digest = hashlib.sha256(b"same").hexdigest()
        if origin == "move":
            staged = tmp_path / "staged"
            staged.write_bytes(b"same")
            receipt = backend.move_in(staged, key)
        else:
            receipt = backend.create_bytes(b"same", key)
            if origin == "adopt":
                receipt = backend.adopt_existing(
                    key, expected_size=4, expected_sha256=digest
                )
            elif origin == "replace":
                receipt = backend.replace_bytes(b"same", receipt)
            elif origin == "legacy":
                receipt = replace(receipt, token=digest)
        _set_ctime(monkeypatch, path, receipt.ctime_ns)
        assert backend.creation_matches(receipt)
        path.write_bytes(b"diff")
        changed = path.stat()
        assert (changed.st_ino, changed.st_ctime_ns, changed.st_size) == (
            receipt.inode,
            receipt.ctime_ns,
            receipt.size,
        )
        if operation == "match":
            assert not backend.creation_matches(receipt)
        elif operation == "rollback":
            assert not backend.rollback_create(receipt)
        else:
            with pytest.raises(StorageCollisionError):
                backend.replace_bytes(b"new", receipt)
        assert path.read_bytes() == b"diff"
        assert not list(path.parent.glob(".printstash-*"))

    def test_restores_changed_bytes_after_quarantine(self, backend, owned, monkeypatch):
        receipt = owned(b"same")
        path = Path(receipt.key)
        rename = os.replace

        def race(src, dest, *args, **kwargs):
            rename(src, dest, *args, **kwargs)
            if src == path:
                Path(dest).write_bytes(b"diff")

        monkeypatch.setattr(os, "replace", race)
        assert not backend.rollback_create(receipt)
        assert path.read_bytes() == b"diff"

    def test_preserves_quarantine_changed_during_publication(
        self, backend, owned, monkeypatch
    ):
        receipt = owned(b"same")
        path = Path(receipt.key)
        publish = storage_local.publish_staged_file

        def race(src, dest, **kwargs):
            result = publish(src, dest, **kwargs)
            [quarantine] = path.parent.glob(".printstash-quarantine-*")
            quarantine.write_bytes(b"diff")
            return result

        monkeypatch.setattr(storage_local, "publish_staged_file", race)
        replacement = backend.replace_bytes(b"new", receipt)
        assert backend.creation_matches(replacement)
        assert path.read_bytes() == b"new"
        [saved] = path.parent.glob(".printstash-quarantine-*")
        assert saved.read_bytes() == b"diff"

    def test_compares_content_when_generations_share_metadata(
        self, backend, owned, monkeypatch
    ):
        from app.modules.storage.storage_publication import same_creation

        receipt = owned(b"same")
        path = Path(receipt.key)
        _set_ctime(monkeypatch, path, receipt.ctime_ns)
        historical = replace(receipt, token=hashlib.sha256(b"same").hexdigest())
        assert same_creation(receipt, historical)
        assert same_creation(historical, receipt)
        path.write_bytes(b"diff")
        changed = backend.adopt_existing(
            receipt.key,
            expected_size=4,
            expected_sha256=hashlib.sha256(b"diff").hexdigest(),
        )
        assert not same_creation(receipt, changed)
        assert not same_creation(changed, historical)

    def test_stale_staged_digest_cannot_authorize_rollback(self, backend, tmp_path):
        staged = tmp_path / "source"
        staged.write_bytes(b"diff")
        inode = staged.stat().st_ino
        key = backend.blob_key("proof", 3, "file.bin")
        receipt = backend.move_in(
            staged, key, expected_sha256=hashlib.sha256(b"same").hexdigest()
        )

        assert receipt.inode == inode
        assert not backend.creation_matches(receipt)
        assert not backend.rollback_create(receipt)
        assert Path(key).read_bytes() == b"diff"

    def test_reuses_staged_digest_without_rereading(
        self, backend, tmp_path, monkeypatch
    ):
        staged = tmp_path / "source"
        staged.write_bytes(b"same")
        key = backend.blob_key("proof", 2, "file.bin")
        inode = staged.stat().st_ino

        def unexpected_read(fd):
            pytest.fail("staged file was hashed twice")

        with monkeypatch.context() as patch:
            patch.setattr(storage_local, "_descriptor_digest", unexpected_read)
            receipt = backend.move_in(
                staged, key, expected_sha256=hashlib.sha256(b"same").hexdigest()
            )
        assert receipt.inode == inode
        assert backend.rollback_create(receipt)


class TestAdoptExisting:
    def test_distinguishes_equal_bytes_on_distinct_inodes(self, backend):
        key = backend.blob_key("adoption", 1, "same.bin")
        created = backend.create_bytes(b"same", key)
        digest = hashlib.sha256(b"same").hexdigest()
        first = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)
        backend.replace_bytes(b"same", created)

        second = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)

        assert first.inode != second.inode
        assert first.token != second.token

    def test_repeats_the_token_for_the_same_inode(self, backend):
        key = backend.blob_key("adoption", 2, "same.bin")
        backend.create_bytes(b"same", key)
        digest = hashlib.sha256(b"same").hexdigest()
        first = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)

        second = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)

        assert first == second

    def test_distinguishes_same_inode_when_ctime_changes(self, backend, monkeypatch):
        key = backend.blob_key("adoption", 3, "same.bin")
        backend.create_bytes(b"same", key)
        digest = hashlib.sha256(b"same").hexdigest()
        first = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)
        Path(key).write_bytes(b"same")
        _set_ctime(monkeypatch, Path(key), first.ctime_ns + 1)

        second = backend.adopt_existing(key, expected_size=4, expected_sha256=digest)

        assert first.inode == second.inode
        assert first.ctime_ns != second.ctime_ns
        assert not backend.creation_matches(first)
        assert first.token != second.token

    def test_accepts_historical_content_tokens_for_exact_cleanup(self, backend):
        key = backend.blob_key("adoption", 4, "same.bin")
        created = backend.create_bytes(b"same", key)
        historical = replace(created, token=hashlib.sha256(b"same").hexdigest())

        assert backend.creation_matches(historical)
        assert backend.rollback_create(historical)
        assert not backend.exists(key)
