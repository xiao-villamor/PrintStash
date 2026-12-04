"""Exercise a running PrintStash like a client: load a library, crawl GET routes.

Everything is discovered from ``/openapi.json`` and from the data the server
returns, so new routes are audited without editing this file. Path parameters
are resolved by listing the collection that precedes them (``/models`` for
``/models/{model_id}``), a few ids per level. Only GET routes are crawled;
the one write the driver issues is loading the library you point it at.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from itertools import islice

import httpx

SKIP_PATHS = re.compile(r"/(restart|logout|oidc|shutdown)\b|/ws\b|/events\b", re.I)
BODY_CAP = 1024 * 1024
TERMINAL = {"completed", "failed", "cancelled"}


class Driver:
    def __init__(
        self,
        base: str,
        username: str,
        password: str,
        fanout: int = 3,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base = base.rstrip("/")
        self.fanout = fanout
        self.client = httpx.Client(
            base_url=self.base,
            timeout=120,
            follow_redirects=False,
            transport=transport,
        )
        token = self.client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        token.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
        self.spec = self.client.get("/openapi.json").json()
        self._lists: dict[str, list] = {}
        self.unresolved: set[str] = set()
        self.requested = 0

    # -- loading ---------------------------------------------------------
    def choose_storage(self) -> None:
        """A fresh install provisioned from the environment still needs a choice."""
        chosen = self.client.post(
            "/api/v1/setup/prepare-storage", json={"storage_backend": "local"}
        )
        chosen.raise_for_status()

    def load_library(self, root: str, timeout: float = 1800) -> None:
        put = self.client.put(
            "/api/v1/config", json={"external_libraries_enabled": True}
        )
        put.raise_for_status()
        made = self.client.post(
            "/api/v1/libraries",
            json={"name": "audit", "root_path": root, "scan_schedule": ""},
        )
        made.raise_for_status()
        self.client.post(
            f"/api/v1/libraries/{made.json()['id']}/scan"
        ).raise_for_status()
        self.wait_idle(timeout)

    def wait_idle(self, timeout: float, quiet: int = 3) -> None:
        """Wait until no Job is active for ``quiet`` consecutive polls."""
        deadline = time.monotonic() + timeout
        calm = 0
        while time.monotonic() < deadline:
            jobs = self.client.get(
                "/api/v1/jobs", params={"include_system": True, "terminal_limit": 0}
            ).json()
            calm = calm + 1 if all(j["state"] in TERMINAL for j in jobs) else 0
            if calm >= quiet:
                return
            time.sleep(2)
        raise TimeoutError("background jobs did not settle")

    # -- crawl -----------------------------------------------------------
    def operations(self) -> Iterator[tuple[str, dict]]:
        for path, item in self.spec["paths"].items():
            op = item.get("get")
            if op and not SKIP_PATHS.search(path):
                if "text/event-stream" in str(op.get("responses", {})):
                    continue
                yield path, op

    def file_ids(self) -> list:
        """File ids come from Model details: there is no ``/files`` listing."""
        ids: list = []
        for model_id in self.ids_under("/api/v1/models"):
            response = self.client.get(f"/api/v1/models/{model_id}")
            self.requested += 1
            if response.status_code == 200:
                ids += [f["id"] for f in response.json().get("files", []) if "id" in f]
        return ids[: self.fanout]

    def ids_under(self, collection: str) -> list:
        if collection == "/api/v1/files":
            self._lists.setdefault(collection, self.file_ids())
        if collection not in self._lists:
            ids: list = []
            response = self.client.get(collection, params={"limit": self.fanout})
            self.requested += 1
            if response.status_code == 200:
                body = response.json()
                rows = (
                    body
                    if isinstance(body, list)
                    else next((v for v in body.values() if isinstance(v, list)), [])
                    if isinstance(body, dict)
                    else []
                )
                for row in rows:
                    if isinstance(row, dict):
                        value = row.get("id", row.get("slug", row.get("job_id")))
                        if value is not None:
                            ids.append(value)
            self._lists[collection] = ids[: self.fanout]
        return self._lists[collection]

    def concrete(self, template: str) -> Iterator[str]:
        """Concrete paths for a template, a few ids per parameter level."""
        head, sep, tail = template.partition("{")
        if not sep:
            yield template
            return
        rest = tail.split("}", 1)[1]
        collection = head.rstrip("/")
        name = tail.split("}", 1)[0]
        if name == "printer_id":
            collection = "/api/v1/printers"
        elif name == "model_id" and collection.endswith("/fleet/models"):
            collection = "/api/v1/models"
        for value in self.ids_under(collection):
            for path in self.concrete(f"{head}{value}{rest}"):
                yield path

    def query(self, op: dict) -> dict:
        out = {}
        for param in op.get("parameters", []):
            if param["in"] != "query" or not param.get("required"):
                continue
            schema = param.get("schema", {})
            out[param["name"]] = (
                schema.get("default")
                or (schema.get("enum") or [None])[0]
                or {"integer": 1, "boolean": False}.get(schema.get("type"), "a")
            )
        return out

    def get(self, path: str, params: dict) -> int:
        self.requested += 1
        with self.client.stream("GET", path, params=params) as response:
            read = 0
            for chunk in response.iter_bytes():
                read += len(chunk)
                if read >= BODY_CAP:
                    break
            return response.status_code

    def crawl(self, repeats: int = 2) -> dict[str, int]:
        """Call every resolvable GET route ``repeats`` times (cold then warm)."""
        calls: dict[str, int] = {}
        for template, op in sorted(self.operations()):
            paths = list(islice(self.concrete(template), self.fanout))
            if not paths:
                self.unresolved.add(template)
                continue
            for path in paths:
                for _ in range(repeats):
                    calls[path] = self.get(path, self.query(op))
        return calls
