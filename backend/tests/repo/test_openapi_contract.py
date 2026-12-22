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
from tests.paths import BACKEND_DIR, FIXTURES_DIR

CONTRACT_PATH = FIXTURES_DIR / "openapi_contract.json"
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

    # Some tests install deliberately failing, test-only routes on the shared
    # FastAPI instance. They are not part of the product contract and pytest's
    # randomized order must not make the snapshot depend on when they ran.
    paths = document.get("paths")
    if isinstance(paths, dict):
        document["paths"] = {
            path: operations
            for path, operations in paths.items()
            if not path.startswith("/__test__/")
        }

    # Release metadata changes independently of endpoint compatibility.
    info = document.get("info")
    if isinstance(info, dict):
        info.pop("version", None)

    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


class TestOpenapi:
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
