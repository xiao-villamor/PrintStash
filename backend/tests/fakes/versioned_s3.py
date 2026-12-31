"""A versioned bucket over loopback, for the exact deletes a backup relies on.

The real clients speak to it, so the wire request decides the outcome as S3
would: ``DELETE ?versionId=`` removes that generation, answering 204 whether or
not it still exists, and a DELETE without one hides the current generation
behind a marker instead of touching any bytes.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

_DENIED = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<Error><Code>AccessDenied</Code><Message>denied</Message></Error>"
)


@dataclass
class VersionedS3:
    endpoint: str = ""
    denied: bool = False
    objects: dict[str, dict[str, bytes]] = field(default_factory=dict)
    markers: list[str] = field(default_factory=list)
    requests: list[tuple[str, str, str | None]] = field(default_factory=list)

    def put(self, locator: str, version_id: str, body: bytes) -> None:
        """Add one generation at ``bucket/key``."""
        self.objects.setdefault(locator, {})[version_id] = body


@contextmanager
def versioned_s3() -> Iterator[VersionedS3]:
    store = VersionedS3()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass

        def _reply(self, status: int, body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _record(self) -> tuple[str, str | None]:
            target = urlsplit(self.path)
            locator = unquote(target.path).lstrip("/")
            version = parse_qs(target.query).get("versionId", [None])[0]
            store.requests.append((self.command, locator, version))
            return locator, version

        def do_DELETE(self) -> None:
            locator, version = self._record()
            if store.denied:
                self._reply(403, _DENIED)
                return
            if version is None:
                store.markers.append(locator)
            else:
                store.objects.get(locator, {}).pop(version, None)
            self._reply(204)

        def _unexpected(self) -> None:
            self._record()
            self._reply(501)

        do_GET = do_HEAD = do_PUT = do_POST = _unexpected

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    store.endpoint = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield store
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
