"""Every published operation, sent generated requests as each of the four roles.

Contract: whatever a caller sends, the API does not fail, answers with what it
published, changes nothing when it refuses, and gives no role more than its
permission. The requests come from the OpenAPI document and a fixed seed, so a
run is repeatable; a run that did not reach every operation fails as inconclusive.

``tests/api_fuzz`` holds the vault, the requests and the rules. The guide in
``.agents/skills/run-tests`` says how to replay a finding and write its regression.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.db.models import Collection
from app.db.session import get_session_factory
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.schemas.documents import DocumentListItem, DocumentRead
from app.schemas.printer_send_errors import SendDomainError, SendValidationError
from tests.api_fuzz.campaign import Campaign, Network, Report, Verdict
from tests.api_fuzz.generation import Depth
from tests.api_fuzz.installation import installed
from tests.api_fuzz.rows import HIDDEN
from tests.api_fuzz.rules import LEFT_OUT, Role, Rule
from tests.factories import build_document, build_tag

STORED_REQUEST = os.environ.get("PRINTSTASH_API_FUZZ_REQUEST")
SEED = 1120
SECONDS = 170
SHARES = 4
ROLES = (Role.ADMINISTRATOR, Role.OPERATOR, Role.VIEWER, Role.ANONYMOUS)
LIBRARY_READERS = frozenset({Role.ADMINISTRATOR, Role.OPERATOR, Role.VIEWER})
REQUIRED_ROLES = {
    "GET /api/v1/health": {Role.ANONYMOUS},
    "GET /api/v1/auth/providers": {Role.ANONYMOUS},
    "GET /api/v1/collections": LIBRARY_READERS,
    "GET /api/v1/models/browse": LIBRARY_READERS,
    "GET /api/v1/models/{model_id}": LIBRARY_READERS,
    "PATCH /api/v1/models/{model_id}": {Role.ADMINISTRATOR, Role.OPERATOR},
}
REQUIRED_SUCCESSES = {
    *REQUIRED_ROLES,
    "GET /api/v1/artifact-uploads/{session_id}/plan",
    "GET /api/v1/documents",
    "POST /api/v1/documents",
    "GET /api/v1/documents/{document_id}",
    "PUT /api/v1/documents/{document_id}",
    "GET /api/v1/fleet/overview",
    "GET /api/v1/fleet/queue",
    "PATCH /api/v1/fleet/queue/{job_id}",
    "GET /api/v1/printers/{printer_id}/material-state",
    "PUT /api/v1/printers/{printer_id}/material-state/manual",
    "GET /api/v1/saved-views",
    "POST /api/v1/saved-views",
}
FAULTY_OPERATIONS = {
    (Role.ADMINISTRATOR, "POST /error", Rule.SERVER_ERROR),
    (Role.ADMINISTRATOR, "GET /contract", Rule.CONTRACT),
    (Role.ADMINISTRATOR, "POST /refusal/{row}", Rule.REFUSED_CHANGE),
    (Role.ADMINISTRATOR, "POST /stranded", Rule.CONSISTENCY),
    (Role.VIEWER, "GET /hidden", Rule.PERMISSION),
    (Role.VIEWER, "GET /guarded", Rule.PERMISSION),
}


@dataclass(frozen=True)
class Share:
    """The part of the operations one test sends, so that they run in parallel."""

    index: int

    def __str__(self) -> str:
        return f"share-{self.index + 1}-of-{SHARES}"


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch: pytest.MonkeyPatch) -> Network:
    """Refuse every connection the way an unreachable host does."""
    network = Network()
    network.install(monkeypatch)
    return network


@pytest.fixture
def campaign_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, block_real_network: Network
) -> Callable[..., object]:
    """Install a vault without the optional storage driver, as the lite image is."""
    monkeypatch.setitem(sys.modules, "opendal", None)

    @contextmanager
    def on(application: FastAPI, **clock: Callable[[], float]) -> Iterator[Campaign]:
        with installed(tmp_path) as installation:
            yield Campaign(application, installation, block_real_network, **clock)

    return on


def _faulty() -> FastAPI:
    """An application that breaks each rule on one route."""
    application = FastAPI()

    def require_superuser() -> None:
        """Named like the guard the rules look for, and guards nothing."""

    @application.post("/error")
    def error() -> int:
        raise RuntimeError("a fault")

    @application.get("/contract", response_model=int)
    def contract() -> JSONResponse:
        return JSONResponse("text")

    @application.post("/refusal/{row}")
    def refusal(row: int) -> int:
        with get_session_factory().session() as session:
            build_tag(session, name="left behind")
        raise HTTPException(409, "refused")

    @application.post("/stranded")
    def stranded() -> int:
        with get_session_factory().session() as session:
            folder = session.get_one(Collection, 2)
            folder.parent_id = 4
            session.add(folder)
            session.commit()
        return 1

    @application.get("/hidden")
    def hidden() -> str:
        return HIDDEN

    @application.get("/guarded", dependencies=[Depends(require_superuser)])
    def guarded() -> int:
        return 1

    @application.get("/sound/{row}")
    def sound(row: int) -> int:
        return row

    return application


@dataclass(frozen=True)
class Stored:
    """One request a failure printed, sent instead of the campaign."""

    request: str

    def __str__(self) -> str:
        return "stored-request"


def _assert_exercised(report: Report, labels: list[str]) -> None:
    missing = REQUIRED_SUCCESSES.intersection(labels) - report.accepted
    assert not missing, "Missing 2xx response for " + ", ".join(sorted(missing))
    for label in sorted(REQUIRED_ROLES.keys() & set(labels)):
        refused = REQUIRED_ROLES[label] - report.accepted_roles[label]
        assert not refused, (
            f"Missing 2xx response for {label} as {', '.join(sorted(refused))}"
        )
    assert len(report.accepted) >= len(labels) * 0.4, str(report)


class TestPublishedOperations:
    @pytest.mark.parametrize(
        "work",
        [Stored(STORED_REQUEST)]
        if STORED_REQUEST
        else [Share(i) for i in range(SHARES)],
        ids=str,
    )
    def test_every_answer_keeps_the_rules(
        self, app: FastAPI, campaign_on, work: Share | Stored
    ) -> None:
        with campaign_on(app) as campaign:
            if isinstance(work, Stored):
                report = campaign.replay(work.request)
                assert report.verdict is Verdict.CLEAN, str(report)
                return
            eligible = campaign.labels()
            assert REQUIRED_SUCCESSES <= set(eligible)
            labels = eligible[work.index :: SHARES]
            report = campaign.explore(
                ROLES, labels, seed=SEED, depth=Depth(1, 0), seconds=SECONDS
            )

        assert report.verdict is Verdict.CLEAN, str(report)
        _assert_exercised(report, labels)

    def test_the_operations_left_out_are_still_published(self, app: FastAPI) -> None:
        published = {
            f"{method.upper()} {path}"
            for path, item in app.openapi()["paths"].items()
            for method in item
        }

        assert LEFT_OUT.keys() <= published


class TestCampaign:
    def test_requires_an_accepted_library_browse(self) -> None:
        browse = "GET /api/v1/models/browse"
        report = Report(seed=SEED)
        report.record("GET /api/v1/saved-views", 200, Role.ADMINISTRATOR)
        report.record(browse, 403, Role.VIEWER)

        with pytest.raises(AssertionError, match=browse):
            _assert_exercised(report, ["GET /api/v1/saved-views", browse])

    @pytest.mark.parametrize(
        ("operation", "role"),
        [
            ("GET /api/v1/models/browse", Role.VIEWER),
            ("GET /api/v1/models/{model_id}", Role.OPERATOR),
            ("GET /api/v1/collections", Role.VIEWER),
            ("PATCH /api/v1/models/{model_id}", Role.OPERATOR),
            ("GET /api/v1/health", Role.ANONYMOUS),
            ("GET /api/v1/auth/providers", Role.ANONYMOUS),
        ],
    )
    def test_requires_an_accepted_response_for_the_role(
        self, operation: str, role: Role
    ) -> None:
        report = Report(seed=SEED)
        for reader in ROLES:
            report.record(operation, 403 if reader == role else 200, reader)

        with pytest.raises(AssertionError, match=f"{operation} as {role}"):
            _assert_exercised(report, [operation])

        report.record(operation, 200, role)
        _assert_exercised(report, [operation])

    @pytest.mark.parametrize("status", [100, 301, 304, 403, 422])
    def test_requires_a_successful_body_path_despite_the_aggregate(
        self, status: int
    ) -> None:
        required = "POST /api/v1/saved-views"
        report = Report(seed=SEED)
        report.record("GET /api/v1/saved-views", 200, Role.ADMINISTRATOR)
        report.record(required, status, Role.ADMINISTRATOR)

        assert report.accepted == {"GET /api/v1/saved-views"}
        with pytest.raises(AssertionError, match=required):
            _assert_exercised(report, ["GET /api/v1/saved-views", required])

        report.record(required, 201, Role.ADMINISTRATOR)
        _assert_exercised(report, ["GET /api/v1/saved-views", required])

    def test_judges_the_unmodified_payload(self, campaign_on) -> None:
        application = FastAPI()

        @application.get("/example/{row}", response_model=dict[str, datetime])
        def missing_offset(row: int) -> JSONResponse:
            return JSONResponse({"time": "2026-03-01T12:00:00"})

        @application.get("/label", response_model=Literal["2026-03-01T12:00:00"])
        def label() -> JSONResponse:
            return JSONResponse("2026-03-01T12:00:00")

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert report.accepted == {"GET /example/{row}", "GET /label"}
        assert [(f.request.operation, f.rule) for f in report.findings] == [
            ("GET /example/{row}", Rule.CONTRACT)
        ]

    def test_rejects_missing_offsets_on_storage_responses(self, campaign_on) -> None:
        application = FastAPI()

        @application.get(
            "/api/v1/saved-views", response_model=list[dict[str, datetime]]
        )
        def views() -> JSONResponse:
            return JSONResponse([{"created_at": "2026-03-01T12:00:00.123456"}])

        @application.get(
            "/api/v1/artifact-uploads/{session_id}/plan",
            response_model=dict[str, datetime],
        )
        def plan(session_id: str) -> JSONResponse:
            return JSONResponse({"expires_at": "2026-03-01T12:00:00"})

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert {
            (finding.request.operation, finding.rule) for finding in report.findings
        } == {
            ("GET /api/v1/saved-views", Rule.CONTRACT),
            ("GET /api/v1/artifact-uploads/{session_id}/plan", Rule.CONTRACT),
        }

    def test_accepts_document_responses(self, app, campaign_on) -> None:
        labels = ["POST /api/v1/documents", "GET /api/v1/documents"]

        with campaign_on(app) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                labels,
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert report.verdict is Verdict.CLEAN, str(report)
        assert report.accepted == set(labels)

    @pytest.mark.parametrize(
        ("key", "fingerprint", "consistent"),
        [
            ("a" * 64, None, False),
            (None, "b" * 64, False),
            (None, None, True),
            ("a" * 64, "b" * 64, True),
        ],
        ids=["key-only", "fingerprint-only", "unkeyed", "keyed"],
    )
    def test_checks_document_retry_pairs(
        self, campaign_on, key, fingerprint, consistent
    ) -> None:
        application = FastAPI()

        @application.post("/document")
        def store(name: str = "sample") -> int:
            with get_session_factory().session() as session:
                build_document(
                    session,
                    name=name,
                    create_request_key=key,
                    create_request_fingerprint=fingerprint,
                )
            return 1

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert report.accepted == {"POST /document"}
        assert [f.rule for f in report.findings] == (
            [] if consistent else [Rule.CONSISTENCY]
        )
        assert "a" * 64 not in str(report)
        assert "b" * 64 not in str(report)

    @pytest.mark.parametrize(
        ("transient", "found"),
        [(True, []), (False, [Rule.REFUSED_CHANGE])],
        ids=["process-lease", "own-reservation"],
    )
    def test_a_refusal_may_only_raise_the_lease_of_the_process(
        self, campaign_on, tmp_path: Path, transient: bool, found: list[Rule]
    ) -> None:
        application = FastAPI()

        @application.post("/upload/{row}")
        def upload(row: int) -> int:
            reservation = CapacityManager(get_session_factory()).reserve(
                f"upload:{uuid4().hex}",
                [CapacityResource.for_path(tmp_path, 1, role="upload staging")],
                transient=transient,
            )
            if transient:
                reservation.release()
            raise HTTPException(409, "refused")

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert [finding.rule for finding in report.findings] == found

    def test_flags_document_timestamps_without_offsets(self, campaign_on) -> None:
        application = FastAPI()
        item = {
            "id": 1,
            "edit_epoch": "a" * 32,
            "edit_version": 1,
            "name": "Guide",
            "model_id": None,
            "kind": "markdown",
            "updated_at": "2026-03-01T12:00:00.123456",
        }

        @application.post(
            "/api/v1/documents", response_model=DocumentRead, status_code=201
        )
        def create_document() -> JSONResponse:
            return JSONResponse({**item, "body": "Guide"}, status_code=201)

        @application.get(
            "/api/v1/documents/trash", response_model=list[DocumentListItem]
        )
        @application.get("/api/v1/documents", response_model=list[DocumentListItem])
        def list_documents() -> JSONResponse:
            return JSONResponse([item])

        @application.put("/api/v1/documents/{document_id}", response_model=DocumentRead)
        def update_document(document_id: int) -> JSONResponse:
            return JSONResponse({**item, "id": document_id, "body": "Guide"})

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert {
            (finding.request.operation, finding.rule) for finding in report.findings
        } == {
            ("POST /api/v1/documents", Rule.CONTRACT),
            ("GET /api/v1/documents", Rule.CONTRACT),
            ("GET /api/v1/documents/trash", Rule.CONTRACT),
            ("PUT /api/v1/documents/{document_id}", Rule.CONTRACT),
        }

    def test_replay_counts_an_accepted_operation(self, campaign_on) -> None:
        label = "GET /sound/{row}"
        stored = json.dumps(
            {
                "role": Role.ADMINISTRATOR,
                "request": {
                    "operation": label,
                    "method": "GET",
                    "url": "/sound/1",
                    "headers": {},
                    "body": "",
                },
            }
        )

        with campaign_on(_faulty()) as campaign:
            report = campaign.replay(stored)

        assert report.attempted == report.accepted == {label}
        assert report.accepted_roles == {label: {Role.ADMINISTRATOR}}
        assert report.requests == 1

    def test_send_refusals_do_not_prove_acceptance(self, app, campaign_on) -> None:
        label = "POST /api/v1/printers/{printer_id}/send"

        with campaign_on(app) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                [label],
                seed=SEED,
                depth=Depth(1, 0),
                seconds=SECONDS,
            )

        assert report.verdict is Verdict.CLEAN, str(report)
        assert report.attempted == {label}
        assert report.accepted == set()
        assert f"insufficient evidence of acceptance: {label}" in str(report)

    @pytest.mark.parametrize("status", [409, 422])
    def test_flags_a_malformed_declared_refusal(self, campaign_on, status):
        application = FastAPI()

        @application.post(
            "/api/v1/fleet/batches", responses={status: {"model": SendValidationError}}
        )
        def refuse() -> JSONResponse:
            return JSONResponse({"detail": "private value"}, status_code=status)

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert [finding.rule for finding in report.findings] == [Rule.CONTRACT]
        assert "private value" not in str(report)
        assert f"{status} outside" in str(report)

    def test_flags_a_malformed_send_refusal(self, campaign_on) -> None:
        application = FastAPI()

        @application.post(
            "/api/v1/printers/{printer_id}/send",
            responses={422: {"model": SendDomainError | SendValidationError}},
        )
        def send(printer_id: int) -> JSONResponse:
            return JSONResponse({"detail": "private value"}, status_code=422)

        with campaign_on(application) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                campaign.labels(),
                seed=SEED,
                depth=Depth(0, 0),
                seconds=SECONDS,
            )

        assert [finding.rule for finding in report.findings] == [Rule.CONTRACT]
        assert "private value" not in str(report)

    def test_reports_each_broken_rule_once(self, campaign_on) -> None:
        with campaign_on(_faulty()) as campaign:
            reports = [
                campaign.explore(
                    [role], labels, seed=SEED, depth=Depth(1, 0), seconds=SECONDS
                )
                for role, labels in (
                    (
                        Role.ADMINISTRATOR,
                        [x for x in campaign.labels() if x != "GET /hidden"],
                    ),
                    (Role.VIEWER, ["GET /hidden", "GET /guarded", "GET /sound/{row}"]),
                )
            ]

        found = [
            (f.role, f.request.operation, f.rule) for r in reports for f in r.findings
        ]
        assert sorted(found) == sorted(FAULTY_OPERATIONS)

    def test_an_empty_campaign_is_inconclusive(self, campaign_on) -> None:
        with campaign_on(_faulty()) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR], [], seed=SEED, depth=Depth(1, 0), seconds=SECONDS
            )

        assert report.verdict is Verdict.INCONCLUSIVE
        assert report.attempted == set()

    def test_running_out_of_time_is_inconclusive(self, campaign_on) -> None:
        ticks = iter(range(1000))
        with campaign_on(_faulty(), clock=lambda: float(next(ticks))) as campaign:
            report = campaign.explore(
                [Role.ADMINISTRATOR],
                ["GET /sound/{row}", "GET /guarded"],
                seed=SEED,
                depth=Depth(1, 0),
                seconds=3,
            )

        assert report.verdict is Verdict.INCONCLUSIVE
        assert report.attempted == {"GET /sound/{row}"}
        assert report.unreached == ["GET /sound/{row}", "GET /guarded"]
        assert "out of time before 2 operations" in str(report)

    def test_a_finding_replays_from_what_the_report_prints(self, campaign_on) -> None:
        with campaign_on(_faulty()) as campaign:
            explored = campaign.explore(
                [Role.ADMINISTRATOR],
                ["POST /refusal/{row}"],
                seed=SEED,
                depth=Depth(1, 0),
                seconds=SECONDS,
            )
            stored = str(explored).partition("PRINTSTASH_API_FUZZ_REQUEST='")[2]
            replayed = campaign.replay(stored.partition("'")[0])

        assert replayed.findings == explored.findings
