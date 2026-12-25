"""A snapshot of the public API, so a breaking change has to be deliberate.

The OpenAPI document is what the frontend, the browser extension and any
self-hoster's script are written against. A renamed field or a changed status code
is invisible in the backend's own tests and breaks all three.

So the whole document is snapshotted and compared. Release metadata is stripped
(a version bump is not an API change) and test-only routes are filtered out, since
`pytest-randomly` would otherwise make the snapshot depend on which test ran
first.

When this fails the diff is the review: regenerate with
`UPDATE_OPENAPI_CONTRACT=1` only once the change is confirmed intended.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from app.main import app
from tests.paths import BACKEND_DIR, FIXTURES_DIR, REPO_ROOT

CONTRACT_PATH = FIXTURES_DIR / "openapi_contract.json"
JOB_FIELDS = REPO_ROOT / "frontend/src/generated/print-job-fields.ts"
# Derived from this module, so the hint cannot name a file that moved away.
REGENERATE_COMMAND = (
    "UPDATE_OPENAPI_CONTRACT=1 uv run pytest "
    f"{Path(__file__).resolve().relative_to(BACKEND_DIR).as_posix()} -v"
)


SIMILARITY_RESPONSES = {
    ("get", "/similarity/status"): ("200", "SimilarityStatusRead"),
    ("patch", "/similarity/settings"): ("200", "SimilaritySettingsRead"),
    ("post", "/similarity/selection-preview"): ("200", "SimilaritySelectionPreview"),
    ("post", "/similarity/runs"): ("202", "SimilarityRunRead"),
    ("get", "/similarity/runs"): ("200", "SimilarityRunPage"),
    ("get", "/similarity/runs/{run_id}"): ("200", "SimilarityRunRead"),
    ("post", "/similarity/runs/{run_id}/cancel"): ("200", "SimilarityRunRead"),
    ("get", "/similarity/candidates"): ("200", "SimilarityCandidatePage"),
    ("get", "/similarity/candidates/{candidate_id}"): (
        "200",
        "SimilarityCandidateDetail",
    ),
    ("post", "/similarity/candidates/{candidate_id}/decision"): (
        "200",
        "SimilarityDecisionResult",
    ),
    ("get", "/models/{model_id}/similar"): ("200", "SimilarityCandidatePage"),
    ("post", "/models/{model_id}/similar/query"): ("200", "SimilarityQueryResult"),
    ("post", "/similarity/search"): ("200", "SemanticNeighbors"),
}


def _canonical_contract() -> str:
    document = copy.deepcopy(app.openapi())

    # Release metadata changes independently of endpoint compatibility.
    info = document.get("info")
    if isinstance(info, dict):
        info.pop("version", None)

    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _job_field_type(field: dict, schemas: dict) -> str:
    if "$ref" in field:
        field = schemas[field["$ref"].removeprefix("#/components/schemas/")]
    if "anyOf" in field:
        return " | ".join(_job_field_type(part, schemas) for part in field["anyOf"])
    if "enum" in field:
        return " | ".join(json.dumps(value) for value in field["enum"])
    return {
        "integer": "number",
        "number": "number",
        "string": "string",
        "boolean": "boolean",
        "null": "null",
    }[field["type"]]


def _job_fields(schemas: dict) -> str:
    job = schemas["PrintJobRead"]
    fields = [
        f"  {name}: {_job_field_type(job['properties'][name], schemas)};"
        for name in job["required"]
    ]
    return "\n".join(["export interface PrintJobFields {", *fields, "}", ""])


class TestOpenapi:
    def test_requires_the_printer_file_deletion_tag(self) -> None:
        path = "/api/v1/printers/{printer_id}/files/{printer_file_id}"
        delete = app.openapi()["paths"][path]["delete"]
        (tag,) = [
            item
            for item in delete["parameters"]
            if item["in"] == "header" and item["name"].lower() == "if-match"
        ]
        assert tag["required"] is True
        assert tag["schema"]["type"] == "string"
        assert {"412", "428"} <= delete["responses"].keys()

    def test_publishes_required_print_job_fields(self) -> None:
        generated = _job_fields(app.openapi()["components"]["schemas"])
        if os.environ.get("UPDATE_OPENAPI_CONTRACT") == "1":
            JOB_FIELDS.write_text(generated, encoding="utf-8")
        assert JOB_FIELDS.is_file(), REGENERATE_COMMAND
        assert JOB_FIELDS.read_text(encoding="utf-8") == generated, REGENERATE_COMMAND

    def test_print_job_requires_nullable_printer(self) -> None:
        job = app.openapi()["components"]["schemas"]["PrintJobRead"]
        assert "printer_id" in job["required"]
        assert {"type": "null"} in job["properties"]["printer_id"]["anyOf"]
        assert "artifact_evidence" in job["required"]
        assert "stock_held" not in job["required"]
        assert job["properties"]["stock_held"]["type"] == "boolean"

    def test_openapi_contract(self) -> None:
        current_contract = _canonical_contract()

        if os.environ.get("UPDATE_OPENAPI_CONTRACT") == "1":
            CONTRACT_PATH.write_text(current_contract, encoding="utf-8")

        expected_contract = CONTRACT_PATH.read_text(encoding="utf-8")
        assert current_contract == expected_contract, (
            "OpenAPI contract changed. Review the diff; if the change is intentional, "
            f"regenerate the fixture with:\n{REGENERATE_COMMAND}"
        )

    @pytest.mark.parametrize(
        ("method", "path", "status"),
        [
            ("delete", "/api/v1/admin/{resource}/{resource_id}", "204"),
            ("get", "/api/v1/auth/oidc/login", "302"),
            ("get", "/api/v1/auth/oidc/callback", "302"),
        ],
        ids=["admin-delete", "oidc-login", "oidc-callback"],
    )
    def test_publishes_the_status_a_bodyless_answer_has(
        self, method: str, path: str, status: str
    ) -> None:
        responses = app.openapi()["paths"][path][method]["responses"]

        assert [code for code in responses if code < "400"] == [status]

    def test_regeneration_hint_names_this_module(self) -> None:
        # Run from backend/, the command must reach the snapshot test itself.
        target = REGENERATE_COMMAND.split()[-2]

        assert (BACKEND_DIR / target).resolve() == Path(__file__).resolve()

    def test_publishes_the_shared_model_projection(self) -> None:
        # The frontend's share contract test reads this schema; an untyped
        # route would publish `{}` and leave the consumer unchecked.
        operation = app.openapi()["paths"]["/api/v1/share/{token}"]["get"]
        response = operation["responses"]["200"]["content"]["application/json"]

        assert response["schema"] == {"$ref": "#/components/schemas/PublicModelRead"}

    @pytest.mark.parametrize(
        "operation,success",
        SIMILARITY_RESPONSES.items(),
        ids=[f"{method}-{path}" for method, path in SIMILARITY_RESPONSES],
    )
    def test_publishes_similarity_response(
        self, operation: tuple[str, str], success: tuple[str, str]
    ) -> None:
        method, path = operation
        status, component = success
        responses = app.openapi()["paths"][f"/api/v1{path}"][method]["responses"]

        assert {code for code in responses if code.startswith("2")} == {status}
        assert responses[status]["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{component}"
        }

    def test_registers_every_similarity_response(self) -> None:
        """A new operation names its schema here instead of publishing `{}`."""
        published = {
            (method, path.removeprefix("/api/v1"))
            for path, operations in app.openapi()["paths"].items()
            for method, operation in operations.items()
            if "similarity" in operation.get("tags", [])
        }

        assert published == set(SIMILARITY_RESPONSES)
