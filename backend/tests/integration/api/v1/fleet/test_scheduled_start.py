"""The start time of a queued print, over HTTP.

Every instant enters with an offset and leaves in UTC. Whoever changes a batch's
time changes it for every waiting copy, so they need the print role on each
printer those copies are headed for. The preview reads prices, so it asks for the
same roles as queueing the print.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    File,
    Printer,
    PrinterRole,
    PrinterStatus,
    StartMode,
    User,
)
from app.modules.printing import fleet, start_schedule
from app.modules.printing import jobs as dispatch_jobs
from app.schemas.fleet import BatchCreate
from tests.factories import (
    a_gcode_artifact,
    bearer,
    build_collection,
    build_metadata,
    build_print_job,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.energy_tariffs import build_energy_tariff

QUEUE = "/api/v1/fleet/queue"
PREVIEW = "/api/v1/fleet/cheapest-start"
NOW = datetime(2026, 1, 5, 18)
NIGHT = "2026-01-05T22:00:00Z"
MORNING = "2026-01-06T08:00:00Z"


@pytest.fixture
def evening(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_schedule, "utcnow", lambda: NOW)


@pytest.fixture
def printer(db_session: Session) -> Printer:
    printer = build_printer(db_session, name="Night printer")
    build_energy_tariff(db_session, printer)
    return printer


@pytest.fixture
def artifact(db_session: Session) -> File:
    collection = build_collection(db_session, name="Parts")
    artifact = a_gcode_artifact(db_session, "Night cube", collection=collection)
    build_metadata(db_session, artifact, estimated_time_s=7200)
    return artifact


@pytest.fixture
def member(db_session: Session, artifact: File) -> User:
    """Someone who may print the file, with no printer of their own yet."""
    user = build_user(db_session, "member")
    grant_collection_role(db_session, user, artifact.model.collection_id, role="edit")
    return user


@pytest.fixture
def nudges(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    seen: list[object] = []
    monkeypatch.setattr("app.modules.work.nudge", lambda name, **_: seen.append(name))
    return seen


def body(artifact: File, printer: Printer, **start: str) -> dict[str, object]:
    return {"file_id": artifact.id, "printer_id": printer.id, "start": start}


@pytest.mark.usefixtures("evening")
class TestQueueAtATime:
    def test_stores_an_offset_time_as_utc(
        self, client: TestClient, auth_headers, artifact: File, printer: Printer
    ) -> None:
        reply = client.post(
            QUEUE,
            headers=auth_headers,
            json=body(
                artifact, printer, mode="at_time", at="2026-01-05T23:00:00+01:00"
            ),
        )

        assert reply.status_code == 201, reply.text
        job = reply.json()
        assert (job["start_mode"], job["scheduled_start_at"]) == ("at_time", NIGHT)
        assert job["latest_start_at"] is None

    def test_queues_at_the_cheapest_time(
        self, client: TestClient, auth_headers, artifact: File, printer: Printer
    ) -> None:
        reply = client.post(
            QUEUE,
            headers=auth_headers,
            json=body(artifact, printer, mode="cheapest", latest_start_at=MORNING),
        )

        assert reply.status_code == 201, reply.text
        job = reply.json()
        assert (job["scheduled_start_at"], job["latest_start_at"]) == (NIGHT, MORNING)

    def test_starts_as_soon_as_possible_by_default(
        self, client: TestClient, auth_headers, artifact: File, printer: Printer
    ) -> None:
        payload = {"file_id": artifact.id, "printer_id": printer.id}

        job = client.post(QUEUE, headers=auth_headers, json=payload).json()

        assert (job["start_mode"], job["scheduled_start_at"]) == (None, None)

    def test_a_retried_request_survives_its_own_time(
        self,
        client: TestClient,
        auth_headers,
        artifact: File,
        printer: Printer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        headers = auth_headers | {"Idempotency-Key": str(uuid4())}
        payload = body(artifact, printer, mode="at_time", at=NIGHT)
        first = client.post(QUEUE, headers=headers, json=payload)
        monkeypatch.setattr(start_schedule, "utcnow", lambda: NOW + timedelta(hours=12))

        again = client.post(QUEUE, headers=headers, json=payload)

        assert again.status_code == 201, again.text
        assert again.json()["id"] == first.json()["id"]

    def test_the_same_key_with_another_time_is_a_conflict(
        self, client: TestClient, auth_headers, artifact: File, printer: Printer
    ) -> None:
        headers = auth_headers | {"Idempotency-Key": str(uuid4())}
        client.post(
            QUEUE,
            headers=headers,
            json=body(artifact, printer, mode="at_time", at=NIGHT),
        )

        changed = client.post(
            QUEUE,
            headers=headers,
            json=body(artifact, printer, mode="at_time", at=MORNING),
        )

        assert changed.status_code == 409, changed.text

    @pytest.mark.parametrize(
        ("start", "status", "detail"),
        [
            pytest.param(
                {"mode": "at_time", "at": "2026-01-05T17:00:00Z"},
                400,
                "start_time_past",
                id="past",
            ),
            pytest.param(
                {"mode": "at_time", "at": "2026-01-05T22:00:00"}, 422, None, id="naive"
            ),
            pytest.param({"mode": "at_time"}, 422, None, id="no-time"),
            pytest.param({"mode": "cheapest"}, 422, None, id="no-latest"),
            pytest.param({"mode": "asap", "at": NIGHT}, 422, None, id="asap-at"),
            pytest.param({"mode": "tonight"}, 422, None, id="unknown-mode"),
        ],
    )
    def test_refuses_a_start_it_cannot_honour(
        self,
        client: TestClient,
        auth_headers,
        artifact: File,
        printer: Printer,
        start: dict[str, str],
        status: int,
        detail: str | None,
    ) -> None:
        reply = client.post(
            QUEUE, headers=auth_headers, json=body(artifact, printer, **start)
        )

        assert reply.status_code == status, reply.text
        assert detail is None or reply.json()["detail"] == detail
        assert client.get(QUEUE, headers=auth_headers).json() == []


@pytest.mark.usefixtures("evening")
class TestChangeTheTime:
    def test_a_new_time_reaches_the_dispatcher(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        artifact: File,
        printer: Printer,
        nudges: list[object],
    ) -> None:
        job = build_print_job(db_session, artifact, printer=printer)

        changed = client.patch(
            f"{QUEUE}/{job.id}",
            headers=auth_headers,
            json={"start": {"mode": "at_time", "at": NIGHT}},
        )

        assert changed.status_code == 200, changed.text
        assert changed.json()["scheduled_start_at"] == NIGHT
        assert nudges == [dispatch_jobs.JobKind.PRINTING_DISPATCH]

    def test_a_member_starts_their_print_now(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
        member: User,
    ) -> None:
        grant_printer_role(db_session, member, printer, PrinterRole.PRINT)
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            start_mode=StartMode.AT_TIME,
            scheduled_start_at=NOW + timedelta(hours=4),
        )

        changed = client.patch(
            f"{QUEUE}/{job.id}",
            headers=bearer(member),
            json={"start": {"mode": "asap"}},
        )

        assert changed.status_code == 200, changed.text
        assert changed.json()["start_mode"] is None

    @pytest.mark.parametrize("role", [None, PrinterRole.VIEW], ids=["none", "view"])
    def test_refuses_someone_who_may_not_print_there(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
        member: User,
        role: PrinterRole | None,
    ) -> None:
        if role is not None:
            grant_printer_role(db_session, member, printer, role)
        job = build_print_job(db_session, artifact, printer=printer)

        reply = client.patch(
            f"{QUEUE}/{job.id}",
            headers=bearer(member),
            json={"start": {"mode": "at_time", "at": NIGHT}},
        )

        db_session.refresh(job)
        assert reply.status_code == 403, reply.text
        assert job.scheduled_start_at is None

    def test_refuses_a_batch_with_a_copy_on_another_persons_printer(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
        member: User,
    ) -> None:
        private = build_printer(db_session, name="Private")
        grant_printer_role(db_session, member, printer, PrinterRole.PRINT)
        _, (mine, theirs) = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=artifact.id,
                quantity=2,
                strategy="manual",
                printer_id=printer.id,
            ),
            build_user(db_session, "owner", superuser=True),
        )
        theirs.printer_id = private.id
        db_session.commit()

        reply = client.patch(
            f"{QUEUE}/{mine.id}",
            headers=bearer(member),
            json={"start": {"mode": "at_time", "at": NIGHT}},
        )

        db_session.expire_all()
        assert reply.status_code == 403, reply.text
        assert (mine.scheduled_start_at, theirs.scheduled_start_at) == (None, None)


@pytest.mark.usefixtures("evening")
class TestPreviewTheCheapestStart:
    def _params(self, artifact: File, printer: Printer | None, **extra: str):
        params = {"file_id": artifact.id, "latest_start_at": MORNING} | extra
        return params | ({"printer_id": printer.id} if printer else {})

    def test_shows_the_start_to_someone_who_may_print(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
        member: User,
    ) -> None:
        grant_printer_role(db_session, member, printer, PrinterRole.PRINT)

        reply = client.get(
            PREVIEW, headers=bearer(member), params=self._params(artifact, printer)
        )

        assert reply.status_code == 200, reply.text
        assert reply.json() == {
            "status": "available",
            "start_at": NIGHT,
            "saving_percent": pytest.approx(200 / 3),
            "saving_amount": None,
            "currency": "EUR",
        }

    def test_says_why_there_is_no_cheapest_start(
        self, client: TestClient, auth_headers, db_session: Session, artifact: File
    ) -> None:
        printer = build_printer(db_session, name="No tariff")

        reply = client.get(
            PREVIEW, headers=auth_headers, params=self._params(artifact, printer)
        )

        assert reply.json() == {
            "status": "unavailable",
            "reason": "cheapest_start_no_tariff",
        }

    @pytest.mark.parametrize(
        ("role", "own_printer", "strategy"),
        [
            pytest.param(PrinterRole.VIEW, True, "manual", id="view-role"),
            pytest.param(None, True, "manual", id="no-role"),
            pytest.param(PrinterRole.PRINT, False, "manual", id="no-printer-named"),
            pytest.param(PrinterRole.PRINT, True, "least_busy", id="automatic"),
        ],
    )
    def test_refuses_someone_who_could_not_queue_it(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
        member: User,
        role: PrinterRole | None,
        own_printer: bool,
        strategy: str,
    ) -> None:
        if role is not None:
            grant_printer_role(db_session, member, printer, role)

        reply = client.get(
            PREVIEW,
            headers=bearer(member),
            params=self._params(
                artifact, printer if own_printer else None, strategy=strategy
            ),
        )

        assert reply.status_code == 403, reply.text

    def test_refuses_a_file_the_caller_may_not_print(
        self,
        client: TestClient,
        db_session: Session,
        artifact: File,
        printer: Printer,
    ) -> None:
        stranger = build_user(db_session, "stranger")
        grant_printer_role(db_session, stranger, printer, PrinterRole.PRINT)

        reply = client.get(
            PREVIEW, headers=bearer(stranger), params=self._params(artifact, printer)
        )

        assert reply.status_code in {403, 404}, reply.text

    def test_requires_a_session(
        self, client: TestClient, artifact: File, printer: Printer
    ) -> None:
        reply = client.get(PREVIEW, params=self._params(artifact, printer))

        assert reply.status_code == 401


class TestNextJob:
    @pytest.fixture
    def queue(self, db_session: Session, artifact: File):
        """A busy printer with one print for later ahead of one that may start."""
        printer = build_printer(db_session, name="Busy", status=PrinterStatus.PRINTING)
        start = utcnow().replace(tzinfo=None, microsecond=0) + timedelta(hours=5)
        later = build_print_job(
            db_session,
            artifact,
            printer=printer,
            queue_position=1,
            start_mode=StartMode.AT_TIME,
            scheduled_start_at=start,
        )
        return printer, later, f"{start.isoformat()}Z"

    def test_shows_when_the_only_job_starts(
        self, client: TestClient, auth_headers, queue
    ) -> None:
        _, later, start = queue

        board = client.get("/api/v1/fleet/summary", headers=auth_headers).json()
        home = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        [row] = board["printers"]
        assert (row["next_job_id"], row["next_start_at"]) == (later.id, start)
        upcoming = home["running"][0]["next_job"]
        assert (upcoming["id"], upcoming["start_at"]) == (later.id, start)
        assert (board["attention_jobs"], home["attention"]) == (0, [])

    def test_puts_a_job_that_may_start_first(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        artifact: File,
        queue,
    ) -> None:
        printer, _, _ = queue
        ready = build_print_job(db_session, artifact, printer=printer, queue_position=2)

        board = client.get("/api/v1/fleet/summary", headers=auth_headers).json()
        home = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        [row] = board["printers"]
        assert (row["next_job_id"], row["next_start_at"]) == (ready.id, None)
        upcoming = home["running"][0]["next_job"]
        assert (upcoming["id"], upcoming["start_at"]) == (ready.id, None)
