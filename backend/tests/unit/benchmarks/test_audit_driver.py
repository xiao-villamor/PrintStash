"""The audit driver finds ids for path parameters from the server's own data."""

from __future__ import annotations

import httpx

from benchmarks.audit.driver import Driver

SPEC = {
    "paths": {
        "/api/v1/models": {"get": {"summary": "x"}},
        "/api/v1/models/{model_id}": {"get": {"summary": "x"}},
        "/api/v1/models/{model_id}/provenance": {"get": {"summary": "x"}},
        "/api/v1/files/{file_id}/thumbnail": {"get": {"summary": "x"}},
        "/api/v1/printers/{printer_id}/log": {"get": {"summary": "x"}},
        "/api/v1/printers": {"get": {"summary": "x"}},
        "/api/v1/orphans/{orphan_id}": {"get": {"summary": "x"}},
        "/api/v1/auth/logout": {"get": {"summary": "x"}},
        "/api/v1/events": {"get": {"summary": "x"}},
        "/api/v1/things": {"post": {"summary": "x"}},
    }
}


def server(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    body = {
        "/api/v1/auth/login": {"access_token": "t"},
        "/openapi.json": SPEC,
        "/api/v1/models": [{"id": 1}, {"id": 2}],
        "/api/v1/models/1": {"files": [{"id": 10}, {"id": 11}]},
        "/api/v1/models/2": {"files": [{"id": 20}]},
        "/api/v1/printers": {"items": [{"id": 7}]},
    }.get(path)
    return httpx.Response(200 if body is not None else 404, json=body)


def driver(fanout: int = 3) -> Driver:
    return Driver("http://t", "u", "p", fanout, transport=httpx.MockTransport(server))


class TestOperations:
    def test_only_safe_get_routes_are_audited(self):
        paths = [path for path, _ in driver().operations()]
        assert "/api/v1/things" not in paths
        assert "/api/v1/auth/logout" not in paths
        assert "/api/v1/events" not in paths
        assert "/api/v1/models" in paths


class TestConcrete:
    def test_parameter_ids_come_from_the_preceding_collection(self):
        assert list(driver().concrete("/api/v1/models/{model_id}/provenance")) == [
            "/api/v1/models/1/provenance",
            "/api/v1/models/2/provenance",
        ]

    def test_file_ids_come_from_model_details(self):
        assert list(driver().concrete("/api/v1/files/{file_id}/thumbnail")) == [
            "/api/v1/files/10/thumbnail",
            "/api/v1/files/11/thumbnail",
            "/api/v1/files/20/thumbnail",
        ]

    def test_printers_use_the_printer_list_and_object_wrapped_lists(self):
        assert list(driver().concrete("/api/v1/printers/{printer_id}/log")) == [
            "/api/v1/printers/7/log"
        ]

    def test_fanout_bounds_the_ids_tried(self):
        assert len(list(driver(fanout=1).concrete("/api/v1/models/{model_id}"))) == 1

    def test_unlistable_parameter_yields_nothing(self):
        assert list(driver().concrete("/api/v1/orphans/{orphan_id}")) == []

    def test_crawl_records_unresolved_routes(self):
        d = driver()
        calls = d.crawl(repeats=1)
        assert calls["/api/v1/models/1"] == 200
        assert d.unresolved == {"/api/v1/orphans/{orphan_id}"}
