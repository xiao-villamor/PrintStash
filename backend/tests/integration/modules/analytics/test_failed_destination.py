"""Where a file last failed, which every print dialog checks before it sends it elsewhere."""

from datetime import timedelta

import pytest

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    Model,
    PrinterRole,
    PrintJobState,
    PrintVerdict,
)
from tests.factories import (
    a_gcode_artifact,
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_print_review,
    build_printer,
    grant_collection_role,
    grant_printer_role,
)

URL = "/api/v1/fleet/failed-destination"


class TestFailedDestination:
    @pytest.fixture
    def artifact(self, db_session):
        return a_gcode_artifact(db_session, "Clip")

    @pytest.fixture
    def neptune(self, db_session):
        return build_printer(db_session, name="Neptune 4")

    @pytest.fixture
    def ended(self, db_session, artifact, neptune):
        def end(state, *, hours=0, file=artifact, **fields):
            at = utcnow() - timedelta(days=1) + timedelta(hours=hours)
            return build_print_job(
                db_session,
                file,
                printer=neptune,
                state=state,
                **{
                    "started_at": at - timedelta(minutes=5),
                    "finished_at": at,
                    "printer_name": neptune.name,
                    **fields,
                },
            )

        return end

    @pytest.fixture
    def ask(self, client, auth_headers, artifact):
        def read(headers=auth_headers):
            return client.get(URL, params={"file_id": artifact.id}, headers=headers)

        return read

    def test_names_the_printer_of_the_last_failure(self, ask, ended, neptune) -> None:
        ended(PrintJobState.FAILED)

        assert ask().json() == {"printer": {"id": neptune.id, "name": "Neptune 4"}}

    @pytest.mark.parametrize(
        ("state", "fields"),
        [
            (PrintJobState.COMPLETED, {}),
            (PrintJobState.CANCELLED, {}),
            (PrintJobState.PRINTING, {"finished_at": None}),
            (PrintJobState.FAILED, {"error": "print_end_unexplained"}),
        ],
        ids=["worked", "cancelled", "printing", "unexplained"],
    )
    def test_a_later_attempt_clears_the_failure(self, ask, ended, state, fields):
        ended(PrintJobState.FAILED)
        ended(state, hours=1, **fields)

        assert ask().json() is None

    def test_a_later_upload_keeps_the_failure(self, ask, ended, neptune) -> None:
        ended(PrintJobState.FAILED)
        ended(
            PrintJobState.COMPLETED,
            hours=1,
            started_at=None,
            start_requested_at=None,
        )

        assert ask().json()["printer"]["id"] == neptune.id

    @pytest.mark.parametrize(
        ("reported", "verdict", "fails"),
        [
            (PrintJobState.COMPLETED, PrintVerdict.BAD, True),
            (PrintJobState.FAILED, PrintVerdict.GOOD, False),
        ],
        ids=["judged-bad", "judged-good"],
    )
    def test_a_verdict_overrules_the_printer(
        self, ask, ended, db_session, reported, verdict, fails
    ) -> None:
        build_print_review(db_session, ended(reported), verdict=verdict)

        assert (ask().json() is not None) is fails

    def test_a_queued_job_keeps_the_failure(self, ask, ended, neptune) -> None:
        ended(PrintJobState.FAILED)
        ended(PrintJobState.QUEUED, hours=1, finished_at=None, started_at=None)

        assert ask().json()["printer"]["id"] == neptune.id

    @pytest.mark.parametrize(
        ("error", "fails"),
        [(None, True), ("print_end_unexplained", False)],
        ids=["failed", "unexplained"],
    )
    def test_a_job_queued_again_keeps_what_was_known_of_it(
        self, client, auth_headers, ask, ended, neptune, error, fails
    ) -> None:
        job = ended(PrintJobState.FAILED, retryable=True, error=error)
        retried = client.post(
            f"/api/v1/fleet/queue/{job.id}/retry", headers=auth_headers
        )
        assert retried.json()["state"] == "queued", retried.text

        named = {"printer": {"id": neptune.id, "name": "Neptune 4"}}
        assert ask().json() == (named if fails else None)

    @pytest.mark.parametrize("removal", ["trashed", "purged"])
    def test_a_removed_printer_is_reported_without_its_name(
        self, ask, ended, db_session, neptune, removal
    ) -> None:
        if removal == "trashed":
            ended(PrintJobState.FAILED)
            neptune.deleted_at = utcnow()
            db_session.add(neptune)
            db_session.commit()
        else:
            ended(PrintJobState.FAILED, printer_id=None)

        assert ask().json() == {"printer": None}

    def test_another_file_does_not_count(self, ask, ended, db_session, artifact):
        other = build_file(db_session, db_session.get_one(Model, artifact.model_id))
        ended(PrintJobState.FAILED, file=other)

        assert ask().json() is None


class TestFailedDestinationAccess:
    @pytest.fixture
    def shared(self, db_session, make_user):
        collection = build_collection(db_session)
        artifact = build_file(
            db_session,
            build_model(db_session, collection=collection),
            filename="c.gcode",
        )
        printer = build_printer(db_session, name="Neptune 4")
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            printer_name=printer.name,
        )
        member = make_user()
        return artifact, printer, member, collection

    @pytest.mark.parametrize("sees_printer", [True, False])
    def test_a_member_learns_the_name_of_a_printer_they_can_see(
        self, client, db_session, headers_for, shared, sees_printer
    ) -> None:
        artifact, printer, member, collection = shared
        grant_collection_role(db_session, member, collection, CollectionRole.EDIT)
        if sees_printer:
            grant_printer_role(db_session, member, printer, PrinterRole.PRINT)

        answer = client.get(
            URL, params={"file_id": artifact.id}, headers=headers_for(member)
        )

        assert answer.status_code == 200
        named = {"id": printer.id, "name": "Neptune 4"} if sees_printer else None
        assert answer.json() == {"printer": named}

    def test_refuses_a_file_the_member_cannot_print(
        self, client, headers_for, shared
    ) -> None:
        artifact, _, member, _ = shared

        answer = client.get(
            URL, params={"file_id": artifact.id}, headers=headers_for(member)
        )

        assert answer.status_code in (403, 404)
