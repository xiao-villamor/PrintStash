"""A local host that answers sign-in and S3 requests and records what reaches it."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


@dataclass
class RecordingHost:
    url: str = ""
    requests: list[str] = field(default_factory=list)

    def received(self, secret: str) -> bool:
        return any(secret in request for request in self.requests)


@contextmanager
def recording_host() -> Generator[RecordingHost]:
    host = RecordingHost()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            host.requests.append(
                f"{self.command} {self.path}\n{self.headers}\n{body.decode(errors='replace')}"
            )
            content = b""
            if "openid-configuration" in self.path:
                endpoints = ("authorization_endpoint", "token_endpoint", "jwks_uri")
                document = {name: f"{host.url}/{name}" for name in endpoints}
                document["issuer"] = host.url
                document["token_endpoint_auth_methods_supported"] = [
                    "client_secret_post"
                ]
                content = json.dumps(document).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_PUT = do_POST = do_HEAD = do_DELETE = _answer

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        host.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield host
        finally:
            server.shutdown()
            thread.join()
