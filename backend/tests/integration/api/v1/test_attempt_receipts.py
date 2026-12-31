"""Public attempt evidence stays separate from administrator-only settlement."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import PrintJob, PrintJobState
from app.db.models.production_attempts import (
    MaterialExtractionState,
    ProductionAttempt,
    ProductionAttemptSource,
)
from app.modules.identity.auth import create_access_token
from tests.factories.identity import bearer, build_user
from tests.factories.library import build_file, build_model
from tests.factories.printers import build_print_job, build_printer

BASE = "/api/v1/production-attempts"
DETAIL = {
    "manual": {
        "currency": "EUR",
        "material": "3",
        "machine": "2",
        "electricity": "0.05",
    },
    "reason": "Meter reading confirmed",
    "close": True,
}


@pytest.fixture
def attempt(db_session: Session) -> ProductionAttempt:
    model = build_model(db_session)
    file = build_file(db_session, model)
    printer = build_printer(db_session)
    job = build_print_job(
        db_session, file, printer=printer, state=PrintJobState.COMPLETED
    )
    assert job.id and file.id and model.id
    row = ProductionAttempt(
        historical_job_id=job.id,
        job_id=job.id,
        ordinal=1,
        model_id=model.id,
        file_id=file.id,
        printer_id=printer.id,
        source=ProductionAttemptSource.MANUAL,
        progress=1,
        state=PrintJobState.COMPLETED,
        remote_filename="plate.gcode",
        started_at=utcnow() - timedelta(hours=1),
        finished_at=utcnow(),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


@pytest.fixture
def command(client: TestClient, auth_headers, attempt):
    url = f"{BASE}/{attempt.id}"
    preview = client.get(url + "/cost", headers=auth_headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    return (
        url + "/reconcile",
        {**auth_headers, "Idempotency-Key": "job-1-close"},
        {**DETAIL, "version": data["version"], "preview_hash": data["preview_hash"]},
    )


@pytest.fixture
def closed(client: TestClient, command):
    url, headers, payload = command
    response = client.post(url, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _receipt_url(route: str, attempt, closed) -> str:
    if route == "cost":
        return f"/api/v1/production-attempts/{attempt.id}/cost"
    return f"/api/v1/cost-receipts/{closed['receipt_id']}/history"


def _delete_job(session: Session, attempt, gone: str) -> None:
    job = session.get(PrintJob, attempt.job_id)
    assert job
    if gone == "purged":
        session.delete(job)
    else:
        job.deleted_at = utcnow()
    session.commit()


class TestAttemptReceipts:
    def test_separates_energy_from_costs(
        self, attempt, client: TestClient, auth_headers
    ) -> None:
        data = client.get(
            f"/api/v1/print-jobs/{attempt.job_id}/attempts", headers=auth_headers
        ).json()["items"][0]
        assert data["id"] == attempt.id
        assert "cost" not in data
        reading = client.get(f"{BASE}/{attempt.id}/energy", headers=auth_headers)
        assert reading.status_code == 200
        assert "currency" not in reading.text

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "print-jobs/{job_id}/attempts"),
            ("GET", "production-attempts/{attempt_id}/energy"),
            ("GET", "production-attempts/{attempt_id}/cost"),
            ("GET", "production-attempts/{attempt_id}/proposal"),
            ("POST", "production-attempts/{attempt_id}/reconcile"),
            ("POST", "cost-receipts/1/corrections"),
            ("GET", "cost-receipts/1/history"),
        ],
    )
    def test_denies_unauthorized_attempt(
        self, client: TestClient, db_session: Session, attempt, method: str, path: str
    ) -> None:
        user = build_user(db_session)
        db_session.commit()
        assert user.id
        headers = {
            "Authorization": f"Bearer {create_access_token(user.id, user.username, scope='write')}"
        }
        url = "/api/v1/" + path.format(job_id=attempt.job_id, attempt_id=attempt.id)
        body = (
            DETAIL | {"version": 1, "preview_hash": "0" * 64}
            if method == "POST"
            else None
        )
        headers["Idempotency-Key"] = "operator"
        assert client.request(method, url, json=body).status_code == 401
        assert (
            client.request(method, url, json=body, headers=headers).status_code == 403
        )

    def test_saves_immutable_receipt(self, closed) -> None:
        assert closed["total"] == "5.050000"
        assert closed["state"] == "closed"

    def test_replays_command(self, client: TestClient, command, closed) -> None:
        url, headers, payload = command
        assert client.post(url, headers=headers, json=payload).json() == closed

    def test_detects_conflicting_retry(
        self, client: TestClient, command, closed
    ) -> None:
        url, headers, payload = command
        response = client.post(
            url, headers=headers, json=payload | {"manual": {"material": "12"}}
        )
        assert response.status_code == 409

    def test_retains_original_after_correction(
        self, client: TestClient, auth_headers, closed
    ) -> None:
        receipt = closed["receipt_id"]
        response = client.post(
            f"/api/v1/cost-receipts/{receipt}/corrections",
            headers=auth_headers | {"Idempotency-Key": "replace"},
            json=DETAIL
            | {
                "manual": {"material": "4"},
                "version": closed["version"],
                "preview_hash": closed["preview_hash"],
            },
        )
        assert response.status_code == 200, response.text
        history = client.get(
            f"/api/v1/cost-receipts/{receipt}/history", headers=auth_headers
        ).json()["items"]
        assert [item["total"] for item in history] == ["6.050000", "5.050000"]

    def test_rejects_incomplete_closure(self, client: TestClient, command) -> None:
        url, headers, payload = command
        assert (
            client.post(
                url, headers=headers, json=payload | {"manual": None}
            ).status_code
            == 409
        )

    def test_rejects_stale_preview(self, client: TestClient, command) -> None:
        url, headers, payload = command
        assert (
            client.post(
                url, headers=headers, json=payload | {"preview_hash": "0" * 64}
            ).status_code
            == 409
        )

    def test_closed_receipt_survives_late_data(
        self, client: TestClient, attempt, auth_headers, closed, db_session
    ) -> None:
        attempt.energy_kwh = 0.4
        db_session.commit()
        assert (
            client.get(f"{BASE}/{attempt.id}/cost", headers=auth_headers).json()
            == closed
        )

    def test_energy_never_loads_economic_receipts(
        self, client: TestClient, auth_headers, closed, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.modules.printing.expenses import attempt_receipts

        def unexpected(*_args, **_kwargs):
            pytest.fail("A physical reading must not load a financial snapshot")

        monkeypatch.setattr(attempt_receipts, "latest", unexpected)
        reading = client.get(
            f"{BASE}/{closed['attempt_id']}/energy", headers=auth_headers
        )
        assert reading.status_code == 200
        assert reading.json()["energy_mwh"] == closed["energy"]["energy_mwh"]
        assert set(reading.json()) == {
            "source",
            "energy_mwh",
            "estimated",
            "requires_review",
            "counter_mwh",
            "power_mwh",
            "counter_coverage",
            "power_coverage",
            "alternatives",
            "diagnostics",
        }

    def test_requires_selection_of_per_job_energy_fields(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        attempt,
    ) -> None:
        from app.db.models.types import PrinterProvider

        attempt.provider = PrinterProvider.MOONRAKER
        attempt.energy_fields = [
            {
                "provider": "sensor power",
                "name": name,
                "unit": "kWh",
                "per_job": certified,
                "energy_kwh": amount,
            }
            for name, certified, amount in [
                ("total", False, 180.0),
                ("delta1", True, 0.4),
                ("delta2", True, 0.1),
            ]
        ]
        db_session.commit()
        url = f"{BASE}/{attempt.id}"
        preview = client.get(url + "/cost", headers=auth_headers).json()
        assert preview["energy"]["requires_review"]
        options = preview["energy_fields"]
        assert [row["name"] for row in options] == ["delta1", "delta2"]
        headers = auth_headers | {"Idempotency-Key": "select-field"}
        request = DETAIL | {
            "version": preview["version"],
            "preview_hash": preview["preview_hash"],
        }
        request.pop("energy_kwh", None)
        invalid = client.post(
            url + "/reconcile",
            headers=headers,
            json=request | {"energy_field": "a" * 64},
        )
        assert invalid.status_code == 409
        chosen = client.post(
            url + "/reconcile",
            headers=headers,
            json=request | {"energy_field": options[0]["key"]},
        )
        assert chosen.status_code == 200, chosen.text
        result = chosen.json()
        assert result["energy"]["source"] == "provider"
        assert result["energy"]["energy_mwh"] == 400_000
        assert result["energy"]["evidence"]["selected_field"]["name"] == "delta1"
        assert "delta1" not in client.get(url + "/energy", headers=auth_headers).text

    def test_closed_receipt_requires_review_of_late_proposal(
        self, client: TestClient, attempt, auth_headers, closed, db_session: Session
    ) -> None:
        from app.db.models.attempt_receipts import AttemptSettlement
        from app.db.models.production_attempts import AttemptEnergySource
        from app.db.models.types import PrinterProvider
        from app.modules.printing.expenses import jobs

        attempt.provider = PrinterProvider.MOONRAKER
        attempt.provider_energy_kwh = 0.4
        attempt.energy_kwh = 0.4
        attempt.energy_source = AttemptEnergySource.PROVIDER_HISTORY
        work = db_session.get(AttemptSettlement, attempt.id)
        assert work
        work.due_at = utcnow() - timedelta(seconds=5)
        db_session.commit()
        jobs.settle(db_session, attempt.id)
        db_session.commit()
        url = f"{BASE}/{attempt.id}"
        assert client.get(url + "/cost", headers=auth_headers).json() == closed
        proposal = client.get(url + "/proposal", headers=auth_headers).json()
        assert proposal["energy"]["energy_mwh"] == 400_000
        command = {
            "reason": "Review late evidence",
            "close": True,
            "version": closed["version"],
            "preview_hash": closed["preview_hash"],
        }
        headers = auth_headers | {"Idempotency-Key": "late"}
        correction = f"/api/v1/cost-receipts/{closed['receipt_id']}/corrections"
        assert (
            client.post(
                correction, headers=headers, json=command | {"proposal_hash": "f" * 64}
            ).status_code
            == 409
        )
        updated = client.post(
            correction,
            headers=headers,
            json=command | {"proposal_hash": proposal["preview_hash"]},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["energy"]["energy_mwh"] == 400_000
        assert client.get(url + "/proposal", headers=auth_headers).json() is None

    @pytest.mark.parametrize("gone", ["trashed", "purged"])
    @pytest.mark.parametrize("route", ["cost", "history"])
    def test_admin_reads_the_receipt_of_a_deleted_job(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        closed,
        attempt,
        gone: str,
        route: str,
    ) -> None:
        _delete_job(db_session, attempt, gone)

        response = client.get(
            _receipt_url(route, attempt, closed), headers=auth_headers
        )

        assert response.status_code == 200, response.text
        body = response.json()
        saved = body["items"][0] if route == "history" else body
        assert (saved["receipt_id"], saved["total"]) == (
            closed["receipt_id"],
            closed["total"],
        )

    @pytest.mark.parametrize("route", ["cost", "history"])
    def test_member_cannot_read_the_receipt_of_a_deleted_job(
        self,
        client: TestClient,
        db_session: Session,
        closed,
        attempt,
        make_user,
        route: str,
    ) -> None:
        _delete_job(db_session, attempt, "purged")

        response = client.get(
            _receipt_url(route, attempt, closed),
            headers=bearer(make_user("receipt-reader")),
        )

        assert response.status_code == 403
        assert closed["total"] not in response.text

    def test_receipt_of_a_deleted_job_cannot_be_corrected(
        self, client: TestClient, auth_headers, db_session: Session, closed, attempt
    ) -> None:
        _delete_job(db_session, attempt, "purged")

        response = client.post(
            f"/api/v1/cost-receipts/{closed['receipt_id']}/corrections",
            headers=auth_headers | {"Idempotency-Key": "late"},
            json={
                "version": closed["version"],
                "preview_hash": closed["preview_hash"],
                "reason": "Too late",
            },
        )

        assert response.status_code == 404

    def test_deleted_job_without_a_receipt_has_no_cost(
        self, client: TestClient, auth_headers, db_session: Session, attempt
    ) -> None:
        _delete_job(db_session, attempt, "purged")

        response = client.get(
            f"/api/v1/production-attempts/{attempt.id}/cost", headers=auth_headers
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "attempt_not_found"

    def test_printer_job_list_hides_financial_breakdown(
        self, client: TestClient, db_session: Session, attempt, auth_headers
    ) -> None:
        from app.db.models import Printer, PrinterRole, PrintJob
        from tests.integration.api.v1.printers._helpers import (
            grant_printer,
            user_headers,
        )

        job = db_session.get(PrintJob, attempt.job_id)
        printer = db_session.get(Printer, attempt.printer_id)
        assert job and printer
        job.production_cost = {
            "currency": "EUR",
            "material": 3.0,
            "machine": 2.0,
            "total": 5.0,
            "estimated": False,
        }
        db_session.commit()
        viewer = user_headers(db_session, "energy-observer")
        grant_printer(db_session, "energy-observer", printer, PrinterRole.VIEW)
        url = f"/api/v1/printers/{printer.id}/jobs"
        assert (
            client.get(url, headers=auth_headers).json()[0]["production_cost"]["total"]
            == 5
        )
        assert client.get(url, headers=viewer).json()[0]["production_cost"] is None

    def test_reconciliation_withdraws_superseded_proposal(
        self, client: TestClient, attempt, auth_headers, closed, db_session: Session
    ) -> None:
        from app.db.models.attempt_receipts import AttemptSettlement
        from app.modules.printing.expenses import jobs

        work = db_session.get(AttemptSettlement, attempt.id)
        assert work
        work.proposal = dict(closed, preview_hash="b" * 64)
        work.due_at = utcnow() - timedelta(seconds=5)
        db_session.commit()
        jobs.settle(db_session, attempt.id)
        db_session.commit()
        url = f"{BASE}/{attempt.id}"
        assert client.get(url + "/cost", headers=auth_headers).json() == closed
        assert client.get(url + "/proposal", headers=auth_headers).json() is None

    @pytest.mark.parametrize(
        ("reason", "code"),
        [
            ("revision_unavailable", "material_source_unavailable"),
            ("revision_changed", "material_source_changed"),
            ("revision_or_plate_changed", "material_source_changed"),
            ("plate_unresolved", "material_review"),
            ("currency_unknown", "material_review"),
        ],
    )
    def test_material_review_is_actionable(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        attempt: ProductionAttempt,
        reason: str,
        code: str,
    ) -> None:
        attempt.material_extraction_state = MaterialExtractionState.REVIEW
        attempt.gcode_material_evidence = {"review_reason": reason}
        db_session.commit()
        path = f"{BASE}/{attempt.id}"
        preview = client.get(path + "/cost", headers=auth_headers).json()
        assert code in preview["missing"]
        assert reason not in str(preview)
        assert code not in client.get(path + "/energy", headers=auth_headers).text
        response = client.post(
            path + "/reconcile",
            headers=auth_headers | {"Idempotency-Key": "resolve-material"},
            json=DETAIL
            | {
                "manual": DETAIL["manual"] | {"material": "0"},
                "version": preview["version"],
                "preview_hash": preview["preview_hash"],
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["missing"] == []
        assert response.json()["total"] == "2.050000"
