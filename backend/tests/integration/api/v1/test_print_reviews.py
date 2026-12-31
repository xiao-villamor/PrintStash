"""The wire of a verdict: what is accepted, and who sees it in the job lists."""

import pytest

from app.db.models import PrinterRole, PrintJobState


@pytest.fixture
def printer(make_printer):
    return make_printer("Voron")


@pytest.fixture
def job(make_print_job, make_file, make_model, printer):
    return make_print_job(
        make_file(make_model()), printer=printer, state=PrintJobState.COMPLETED
    )


class TestPrintReview:
    def test_a_verdict_survives_a_reload(
        self, client, auth_headers, printer, job
    ) -> None:
        written = client.put(
            f"/api/v1/print-jobs/{job.id}/review",
            headers=auth_headers,
            json={"verdict": "bad", "failure_category": "adhesion"},
        )
        assert written.status_code == 200, written.text

        [row] = client.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=auth_headers
        ).json()

        assert row["state"] == "completed"
        assert row["can_review"] is True
        assert row["review"] == written.json()
        assert row["review"]["failure_category"] == "adhesion"

    def test_is_removed(self, client, auth_headers, job) -> None:
        url = f"/api/v1/print-jobs/{job.id}/review"
        client.put(url, headers=auth_headers, json={"verdict": "good"})

        removed = client.delete(url, headers=auth_headers)

        [row] = client.get(
            f"/api/v1/models/{job.model_id}/print-jobs", headers=auth_headers
        ).json()
        assert removed.status_code == 204
        assert (row["review"], row["can_review"]) == (None, True)

    @pytest.mark.parametrize(
        "body",
        [
            {"verdict": "good", "failure_category": "clog"},
            {"verdict": "fine"},
            {"verdict": "bad", "failure_category": "gremlins"},
            {},
        ],
        ids=["reason-for-good", "unknown", "unknown-reason", "empty"],
    )
    def test_refuses_a_malformed_verdict(self, client, auth_headers, job, body) -> None:
        written = client.put(
            f"/api/v1/print-jobs/{job.id}/review", headers=auth_headers, json=body
        )

        assert written.status_code == 422

    @pytest.mark.parametrize(
        ("role", "status"), [(PrinterRole.VIEW, 403), (PrinterRole.PRINT, 200)]
    )
    def test_the_print_role_decides(
        self,
        client,
        printer,
        job,
        make_user,
        grant_printer_role,
        headers_for,
        role,
        status,
    ) -> None:
        reader = make_user("reader")
        grant_printer_role(reader, printer, role)
        headers = headers_for(reader)

        written = client.put(
            f"/api/v1/print-jobs/{job.id}/review",
            headers=headers,
            json={"verdict": "good"},
        )
        [row] = client.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=headers
        ).json()

        assert written.status_code == status
        assert row["can_review"] is (status == 200)

    def test_a_stranger_cannot_tell_the_print_exists(
        self, client, job, make_user, headers_for
    ) -> None:
        written = client.delete(
            f"/api/v1/print-jobs/{job.id}/review",
            headers=headers_for(make_user("stranger")),
        )

        assert written.status_code == 404
