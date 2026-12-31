"""WebDAV metadata is conservative even when a server omits or corrupts fields."""

from typing import Iterator

import httpx
import pytest
from lxml import etree

from app.modules.storage import webdav_listing
from app.modules.storage.storage_backend.contracts import StorageConfigurationError
from app.modules.storage.webdav_listing import _entry


def _response(
    *,
    href="/dav/library/models/a.gcode",
    length="6",
    modified=None,
    directory=False,
    status="HTTP/1.1 200 OK",
):
    return etree.fromstring(
        f"""<d:response xmlns:d="DAV:"><d:href>{href}</d:href><d:propstat><d:status>{status}</d:status><d:prop><d:resourcetype>{"<d:collection/>" if directory else ""}</d:resourcetype>{"" if length is None else f"<d:getcontentlength>{length}</d:getcontentlength>"}{"" if modified is None else f"<d:getlastmodified>{modified}</d:getlastmodified>"}<d:getetag>"tag"</d:getetag></d:prop></d:propstat></d:response>"""
    )


class _Body(httpx.SyncByteStream):
    """A response body delivered in chunks that may end in a transport failure."""

    def __init__(self, *chunks: bytes, failure: Exception | None = None) -> None:
        self.chunks = chunks
        self.failure = failure
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks
        if self.failure is not None:
            raise self.failure

    def close(self) -> None:
        self.closed = True


def _multistatus(*responses: etree._Element) -> bytes:
    return (
        b'<d:multistatus xmlns:d="DAV:">'
        + b"".join(etree.tostring(response) for response in responses)
        + b"</d:multistatus>"
    )


def _list(monkeypatch, answer) -> list:
    """List /dav/library through real httpx; *answer* handles the request."""
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        monkeypatch.setattr(webdav_listing.httpx, "stream", client.stream)
        with webdav_listing.iter_webdav_directory(
            "https://unit.test/dav/library",
            root_url="https://unit.test/dav/library",
            username="user",
            password="secret",
        ) as entries:
            return list(entries)


class TestWebDAVEntry:
    @pytest.mark.parametrize("modified", [None, "invalid"])
    def test_unknown_timestamp_remains_unknown(self, modified):
        entry = _entry(_response(modified=modified), "/dav/library")
        assert entry.key == "models/a.gcode"
        assert entry.size == 6
        assert entry.modified_at is None
        assert entry.etag == '"tag"'

    def test_directory_needs_no_content_length(self):
        entry = _entry(_response(directory=True, length=None), "/dav/library")
        assert entry.is_dir is True
        assert entry.size == 0

    def test_root_response_is_not_a_child(self):
        assert (
            _entry(_response(href="/dav/library/", directory=True), "/dav/library")
            is None
        )

    @pytest.mark.parametrize(
        "href,reason",
        [
            ("/outside/a.gcode", "outside_root"),
            ("/dav/library/../a.gcode", "key_invalid"),
            ("/dav/library/a//b.gcode", "key_invalid"),
        ],
    )
    def test_listing_cannot_escape_the_enrolled_root(self, href, reason):
        with pytest.raises(StorageConfigurationError, match=reason):
            _entry(_response(href=href), "/dav/library")

    @pytest.mark.parametrize(
        "length,reason",
        [(None, "size_missing"), ("", "size_missing"), ("-1", "size_invalid")],
    )
    def test_file_size_requires_usable_evidence(self, length, reason):
        with pytest.raises(StorageConfigurationError, match=reason):
            _entry(_response(length=length), "/dav/library")

    def test_error_properties_cannot_supply_content_metadata(self):
        with pytest.raises(StorageConfigurationError, match="size_missing"):
            _entry(_response(status="HTTP/1.1 404 Not Found"), "/dav/library")

    @pytest.mark.parametrize("status", ["malformed", "", "HTTP/1.1 OK"])
    def test_invalid_property_status_refuses_the_listing(self, status):
        with pytest.raises(StorageConfigurationError, match="status_invalid"):
            _entry(_response(status=status), "/dav/library")

    def test_non_numeric_size_refuses_the_listing(self):
        with pytest.raises(ValueError, match="six"):
            _entry(_response(length="six"), "/dav/library")

    def test_undecodable_path_refuses_the_listing(self):
        with pytest.raises(UnicodeDecodeError):
            _entry(_response(href="/dav/library/%ff.gcode"), "/dav/library")

    def test_missing_href_refuses_the_listing(self):
        with pytest.raises(StorageConfigurationError, match="href_missing"):
            _entry(etree.fromstring('<d:response xmlns:d="DAV:"/>'), "/dav/library")


class TestStreamingResponse:
    @pytest.mark.parametrize(
        "exit_mode", ["exhaust", "early", "consumer_error", "malformed", "http_error"]
    )
    def test_response_closes_on_every_consumer_exit(self, monkeypatch, exit_mode):
        from contextlib import contextmanager
        from types import SimpleNamespace

        closed = []
        payload = (
            b'<d:multistatus xmlns:d="DAV:">'
            + etree.tostring(_response(modified="Wed, 01 Jan 2025 00:00:00 GMT"))
            + b"</d:multistatus>"
        )
        if exit_mode == "malformed":
            payload = payload[:-10]

        @contextmanager
        def stream(*args, **kwargs):
            assert kwargs["headers"]["Depth"] == "1"
            assert kwargs["follow_redirects"] is False
            try:
                yield SimpleNamespace(
                    status_code=403 if exit_mode == "http_error" else 207,
                    iter_bytes=lambda **_: iter([payload]),
                )
            finally:
                closed.append(True)

        monkeypatch.setattr(webdav_listing.httpx, "stream", stream)

        def consume():
            with webdav_listing.iter_webdav_directory(
                "https://unit.test/dav/library/models",
                root_url="https://unit.test/dav/library",
                username="user",
                password="secret",
            ) as entries:
                if exit_mode == "early":
                    assert next(entries).key == "models/a.gcode"
                elif exit_mode == "consumer_error":
                    next(entries)
                    raise RuntimeError("consumer stopped")
                else:
                    values = list(entries)
                    assert len(values) == 1
                    assert values[0].modified_at.year == 2025

        if exit_mode in {"consumer_error", "malformed", "http_error"}:
            expected = {
                "consumer_error": RuntimeError,
                "malformed": etree.XMLSyntaxError,
                "http_error": StorageConfigurationError,
            }[exit_mode]
            with pytest.raises(expected):
                consume()
        else:
            consume()
        assert closed == [True]

    def test_lists_children_split_across_chunks(self, monkeypatch):
        payload = _multistatus(
            _response(href="/dav/library/", directory=True),
            _response(href="/dav/library/models/", directory=True, length=None),
            _response(href="/dav/library/a%20b.gcode", length="7"),
        )
        body = _Body(*(payload[i : i + 40] for i in range(0, len(payload), 40)))

        entries = _list(monkeypatch, lambda _: httpx.Response(207, stream=body))

        assert [(entry.key, entry.size, entry.is_dir) for entry in entries] == [
            ("models", 0, True),
            ("a b.gcode", 7, False),
        ]
        assert body.closed is True

    @pytest.mark.parametrize("status", [200, 302, 401, 403, 404, 503])
    def test_any_other_status_is_not_an_empty_directory(self, monkeypatch, status):
        body = _Body(_multistatus())

        with pytest.raises(
            StorageConfigurationError, match=f"^webdav_listing_failed:{status}$"
        ):
            _list(monkeypatch, lambda _: httpx.Response(status, stream=body))

        assert body.closed is True

    def test_refused_connection_is_not_an_empty_directory(self, monkeypatch):
        failure = httpx.ConnectError("connection refused")

        def refuse(_request):
            raise failure

        with pytest.raises(httpx.ConnectError) as raised:
            _list(monkeypatch, refuse)

        assert raised.value is failure

    def test_dropped_connection_never_completes_the_listing(self, monkeypatch):
        body = _Body(
            _multistatus(_response())[:-10], failure=httpx.ReadError("connection reset")
        )

        with pytest.raises(httpx.ReadError, match="connection reset"):
            _list(monkeypatch, lambda _: httpx.Response(207, stream=body))

        assert body.closed is True

    @pytest.mark.parametrize(
        "payload,expected",
        [
            pytest.param(
                _multistatus(_response(), _response(href="/outside/a.gcode")),
                StorageConfigurationError,
                id="invalid-entry",
            ),
            pytest.param(b"<html>login", etree.XMLSyntaxError, id="not-a-listing"),
            pytest.param(b"", etree.XMLSyntaxError, id="empty-body"),
        ],
    )
    def test_invalid_listing_releases_the_response(
        self, monkeypatch, payload, expected
    ):
        body = _Body(payload)

        with pytest.raises(expected):
            _list(monkeypatch, lambda _: httpx.Response(207, stream=body))

        assert body.closed is True
