"""Remote failures are classified by the binding's exception type, not its text.

A provider's message can quote a path, an XML body, or an upstream proxy page.
Matching words such as "404 Not Found" or "412" in that text would turn an
unrelated transport failure into absence or a collision and hide it.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from asyncssh import SFTPNoSuchFile
from opendal.exceptions import AlreadyExists, ConditionNotMatch, NotFound, Unexpected

from app.modules.storage.remote_io_adapters import (
    _is_collision,
    _is_not_found,
    remote_io_for,
)
from app.modules.storage.storage_backend.contracts import StorageConfigurationError
from app.modules.storage.storage_providers import TransportKind, TransportSpec


class TestNotFound:
    @pytest.mark.parametrize(
        "exc",
        [
            FileNotFoundError("missing.stl"),
            NotFound("NotFound (permanent) at stat"),
            SFTPNoSuchFile("No such file"),
        ],
        ids=["builtin", "opendal", "sftp"],
    )
    def test_recognizes_typed_absence(self, exc: Exception) -> None:
        assert _is_not_found(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            Unexpected("Unexpected => proxy answered 404 Not Found"),
            OSError("upstream said 404 not found"),
            KeyError("missing.stl"),
        ],
        ids=["opendal-text", "oserror-text", "keyerror"],
    )
    def test_ignores_absence_named_only_in_the_message(self, exc: Exception) -> None:
        assert _is_not_found(exc) is False


class TestCollision:
    @pytest.mark.parametrize(
        "exc",
        [
            FileExistsError("part.stl"),
            AlreadyExists("AlreadyExists (permanent) at write"),
            ConditionNotMatch("ConditionNotMatch (permanent) at write"),
        ],
        ids=["builtin", "opendal-exists", "opendal-condition"],
    )
    def test_recognizes_typed_create_refusals(self, exc: Exception) -> None:
        assert _is_collision(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            Unexpected("Unexpected => 412 Precondition Failed from the gateway"),
            OSError("file exists check timed out"),
        ],
        ids=["opendal-text", "oserror-text"],
    )
    def test_ignores_collisions_named_only_in_the_message(self, exc: Exception) -> None:
        assert _is_collision(exc) is False


class _ReaderOperator:
    """OpenDAL's file API raises a bare OSError; ``stat`` is typed."""

    def __init__(self, stat_error: Exception | None) -> None:
        self.stat_error = stat_error

    def capability(self):
        return SimpleNamespace(write_with_if_not_exists=True)

    @contextmanager
    def open(self, key, mode, **kwargs):
        # Lazy like OpenDAL: opening succeeds and the first read fails.
        yield SimpleNamespace(read=self._fail)

    @staticmethod
    def _fail(size):
        raise OSError("NotFound (permanent) at read")

    def stat(self, key):
        if self.stat_error is not None:
            raise self.stat_error
        return SimpleNamespace(content_length=1)


def _remote(operator: _ReaderOperator):
    return remote_io_for(
        TransportSpec(
            kind=TransportKind.S3,
            provider="s3",
            namespace="errors",
            options={"bucket": "errors", "root": "", "endpoint_url": "http://s3.test"},
        ),
        operator=operator,
    )


class TestReaderAbsence:
    def test_a_reader_failure_confirmed_absent_is_not_found(self) -> None:
        remote = _remote(_ReaderOperator(NotFound("NotFound (permanent) at stat")))

        with pytest.raises(FileNotFoundError):
            with remote.open_reader(remote.source_key("missing.stl")) as reader:
                reader.read()

    def test_a_reader_failure_on_a_present_object_stays_a_read_failure(self) -> None:
        remote = _remote(_ReaderOperator(None))

        with pytest.raises(
            StorageConfigurationError, match="remote_storage_read_failed"
        ):
            with remote.open_reader(remote.source_key("present.stl")) as reader:
                reader.read()
