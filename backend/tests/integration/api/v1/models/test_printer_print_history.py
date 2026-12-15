"""A printer's revision totals must reconcile with the actual finished jobs."""

from datetime import timedelta

import pytest

from app.core.time import utcnow
from app.db.models import FilamentProfile, File, FileType, Metadata, PrintJobState
from app.modules.printing.print_results import resolve_completion_cost
from app.modules.printing.unattributed import ensure_unattributed_artifact
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)

PATH = "/api/v1/models/stats/prints/printers"
COMPLETED = PrintJobState.COMPLETED
FAILED = PrintJobState.FAILED
CANCELLED = PrintJobState.CANCELLED


@pytest.fixture
def history(db_session):
    now = utcnow()
    printer = build_printer(db_session, name="Test bench")
    other = build_printer(db_session, name="Second bench")
    collection = build_collection(db_session)
    model = build_model(db_session, collection_id=collection.id)
    previous = build_file(db_session, model, file_type=FileType.GCODE, version=1)
    current = build_file(
        db_session, model, file_type=FileType.GCODE, version=2, recommended=True
    )
    profile = FilamentProfile(name="PLA", material_type="PLA", cost_per_kg=20)
    db_session.add(profile)
    assert previous.id is not None
    db_session.add(Metadata(file_id=previous.id, material_type="PLA"))
    db_session.commit()

    def job(file=previous, *, device=printer, state=COMPLETED, **overrides):
        fields = {"created_at": now - timedelta(days=1), **overrides}
        return build_print_job(db_session, file, printer=device, state=state, **fields)

    first = job(filament_used_g=100, production_cost={"total": 9})
    first.filament_g_effective, first.cost = resolve_completion_cost(db_session, first)
    assert first.cost == 2
    db_session.add(first)
    reprint = job(cost=0)
    unknown_cost = job(filament_used_g=100)  # Legacy job with no frozen cost.
    failure = job(current, state=FAILED)
    cancelled = job(current, state=CANCELLED)
    job(created_at=now - timedelta(days=1), finished_at=now - timedelta(days=8), cost=5)
    job(device=other, cost=6)
    job(state=PrintJobState.PRINTING, cost=7)
    job(deleted_at=now, cost=8)
    file_id, _ = ensure_unattributed_artifact(db_session)
    external = job(db_session.get(File, file_id), source="external", state=FAILED)
    return {
        "path": f"{PATH}/{printer.id}",
        "previous": previous,
        "current": current,
        "profile": profile,
        "first": first,
        "reprint": reprint,
        "unknown_cost": unknown_cost,
        "failure": failure,
        "cancelled": cancelled,
        "external": external,
        "collection": collection,
        "model": model,
        "printer": printer,
    }


@pytest.fixture
def report(client, auth_headers, history):
    response = client.get(
        history["path"], params={"period": "7d"}, headers=auth_headers
    )
    assert response.status_code == 200, response.text
    return response.json()


class TestPrinterPrintHistory:
    def test_reports_terminal_jobs_by_recorded_revision(self, history, report):
        assert report["totals"] == {
            "completed": 3,
            "failed": 2,
            "cancelled": 1,
            "known_cost": 2,
            "total_cost": 2,
        }
        previous, current, unknown = report["revisions"]
        assert previous["revision"]["file_id"] == history["previous"].id
        assert previous["revision"]["filename"] == history["previous"].original_filename
        assert previous["revision"]["version"] == 1
        assert previous["completed"] == 3
        assert current["revision"]["file_id"] == history["current"].id
        assert (current["failed"], current["cancelled"]) == (1, 1)
        assert current["total_cost"] is None
        assert unknown["revision"] is None
        assert unknown["failed"] == 1

    def test_reconciles_evidence_across_pages(
        self, client, auth_headers, history, report
    ):
        params = {
            "period": "7d",
            "end_at": report["end_at"],
            "state": "completed",
            "revision": history["previous"].id,
            "limit": 2,
        }
        url = history["path"] + "/jobs"
        first = client.get(url, params=params, headers=auth_headers).json()
        second = client.get(
            url, params=dict(params, offset=2), headers=auth_headers
        ).json()
        assert first["has_more"] is True
        assert second["has_more"] is False
        jobs = first["items"] + second["items"]
        assert [row["id"] for row in jobs] == [
            history["unknown_cost"].id,
            history["reprint"].id,
            history["first"].id,
        ]
        assert len(jobs) == report["totals"]["completed"]
        assert [row["cost"] for row in jobs] == [None, 0, 2]

    def test_keeps_frozen_cost_after_tariff_change(
        self, client, auth_headers, db_session, history, report
    ):
        history["profile"].cost_per_kg = 30
        db_session.add(history["profile"])
        db_session.commit()

        params = {"period": "7d", "end_at": report["end_at"]}
        aggregate = client.get(
            history["path"], params=params, headers=auth_headers
        ).json()
        evidence = client.get(
            history["path"] + "/jobs",
            params=dict(params, state="completed"),
            headers=auth_headers,
        ).json()
        assert aggregate == report
        assert {row["id"]: row["cost"] for row in evidence["items"]} == {
            history["first"].id: 2,
            history["reprint"].id: 0,
            history["unknown_cost"].id: None,
        }

    def test_lists_only_unattributed_jobs_for_unknown_revision(
        self, client, auth_headers, history, report
    ):
        response = client.get(
            history["path"] + "/jobs",
            params={
                "period": "7d",
                "end_at": report["end_at"],
                "revision": "unknown",
                "state": "failed",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        [job] = response.json()["items"]
        assert job["id"] == history["external"].id
        assert job["revision"] is None

    def test_counts_only_jobs_inside_explicit_bounds(
        self, client, auth_headers, history
    ):
        # Only the job that finished eight days ago lies in this past range.
        now = utcnow()
        response = client.get(
            history["path"],
            params={
                "from": (now - timedelta(days=10)).isoformat(),
                "end_at": (now - timedelta(days=5)).isoformat(),
            },
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["totals"] == {
            "completed": 1,
            "failed": 0,
            "cancelled": 0,
            "known_cost": 1,
            "total_cost": 5,
        }

    def test_paginates_revision_groups(self, client, auth_headers, history, report):
        response = client.get(
            history["path"],
            params={
                "period": "7d",
                "end_at": report["end_at"],
                "limit": 1,
                "offset": 1,
            },
            headers=auth_headers,
        )
        assert response.json()["revisions"] == [report["revisions"][1]]
        assert response.json()["has_more"] is True

    @pytest.mark.parametrize("record", ["previous", "model", "collection", "printer"])
    def test_respects_trash_scope(
        self, client, auth_headers, db_session, history, record
    ):
        history[record].deleted_at = utcnow()
        db_session.add(history[record])
        db_session.commit()
        report = client.get(history["path"], headers=auth_headers).json()
        assert all(
            row["revision"] is None
            or row["revision"]["file_id"] != history["previous"].id
            for row in report["revisions"]
        )
        evidence = client.get(
            history["path"] + "/jobs",
            params={"end_at": report["end_at"], "revision": history["previous"].id},
            headers=auth_headers,
        )
        assert evidence.json()["items"] == []

    @pytest.mark.parametrize("suffix", ["", "/jobs"])
    def test_requires_superuser(self, client, user_headers, suffix):
        url = f"{PATH}/1{suffix}?end_at={utcnow().isoformat().replace('+00:00', 'Z')}"
        assert client.get(url).status_code == 401
        assert (
            client.get(url, headers=user_headers("history-member")).status_code == 403
        )

    def test_preserves_historic_statistics_on_the_same_jobs(
        self, client, auth_headers, history
    ):
        response = client.get(
            "/api/v1/models/stats/prints",
            params={"period": "7d"},
            headers=auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total_prints"] == 4
        assert body["total_cost"] == 8  # 2 on the selected printer, 6 on the other one.
        assert body["data_coverage"]["known_cost"] == 3
