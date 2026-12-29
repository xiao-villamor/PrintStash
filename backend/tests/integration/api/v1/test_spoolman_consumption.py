"""Administrative HTTP access to local spool receipts and printer inspection."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, Header
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.core.security import require_superuser
from app.core.time import utcnow
from app.db.models import LibraryRevision, Printer, PrinterProvider, User
from app.db.models.spool_consumption import (
    SpoolConsumptionBasis,
    SpoolConsumptionReason,
    SpoolConsumptionReceipt,
    SpoolConsumptionResolution,
    SpoolConsumptionState,
)
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import spoolman_editing
from app.schemas.editing import EditPrecondition
from tests.factories.ops import build_spool_consumption_receipt
from tests.factories.protocols import MakePrinter

_RECEIPTS = "/api/v1/spoolman/consumption-receipts"
_FINISHED = datetime(2026, 11, 1, 15, 2)
_SELECTED = "selected-printer.invalid"
_OTHER = "other-printer.invalid"
_SPOOLMAN = "http://spoolman.invalid"
_PRIVATE = "sensitive-emulator-detail"


class ProviderWire:
    """Observe egress at the HTTP transport, including accidental requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str]] = []
        self.failure_status: int | None = None
        self.allow_inspection = False

    def request(self, request: httpx.Request) -> httpx.Response:
        method, host, path = request.method, request.url.host, request.url.path
        self.requests.append((method, host, path))
        if not self.allow_inspection:
            pytest.fail(f"Unexpected provider traffic: {method} {host} {path}")
        assert method == "GET" and host == _SELECTED, request.url
        assert request.headers.get("X-Api-Key") == "test-only-printer-key"
        result: dict[str, object]
        if path == "/server/info":
            if self.failure_status is not None:
                return httpx.Response(
                    self.failure_status, text=_PRIVATE, request=request
                )
            result = {"components": ["database", "history"], "failed_components": []}
        elif path == "/server/spoolman/status":
            return httpx.Response(404, request=request)
        elif path == "/server/database/item":
            assert dict(request.url.params) == {
                "namespace": "moonraker",
                "key": "instance_id",
            }
            result = {
                "namespace": "moonraker",
                "key": "instance_id",
                "value": "26f741e39ee24b45895e15537c33e65c",
            }
        else:
            pytest.fail(f"Unexpected provider request: {path}")
        return httpx.Response(200, json={"result": result}, request=request)


@pytest.fixture(autouse=True)
def provider_wire(monkeypatch: pytest.MonkeyPatch) -> ProviderWire:
    wire = ProviderWire()

    def sync_request(
        _transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        return wire.request(request)

    async def async_request(
        _transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        return wire.request(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sync_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_request)
    return wire


@pytest.fixture
def make_receipt(db_session: Session) -> Callable[..., SpoolConsumptionReceipt]:
    def make(printer_id: int = 70, **overrides: Any) -> SpoolConsumptionReceipt:
        overrides.setdefault("finished_at", _FINISHED)
        return build_spool_consumption_receipt(db_session, printer_id, **overrides)

    return make


@pytest.fixture
def selected_printer(make_printer: MakePrinter) -> int:
    printer = make_printer(
        moonraker_url=f"http://{_SELECTED}", api_key="test-only-printer-key"
    )
    assert printer.id is not None
    return printer.id


@pytest.fixture
def integration_enabled(db_session: Session) -> None:
    runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
    runtime_config.set_spoolman_write_enabled(db_session, True)
    runtime_config.set_spoolman_enabled(db_session, True)


def _path(receipt: SpoolConsumptionReceipt) -> str:
    return f"{_RECEIPTS}/{receipt.id}"


def _current_headers(
    client: TestClient, path: str, auth_headers: dict[str, str]
) -> dict[str, str]:
    detail = client.get(path, headers=auth_headers)
    assert detail.status_code == 200, detail.text
    return {**auth_headers, "If-Match": detail.headers["ETag"]}


class TestListReceipts:
    def test_lists_local_review_while_integration_is_disabled(
        self, client, auth_headers, db_session, make_receipt, provider_wire
    ) -> None:
        runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
        runtime_config.set_spoolman_enabled(db_session, False)
        review = make_receipt()
        make_receipt(finished_at=None, state=SpoolConsumptionState.OBSERVING)
        make_receipt(
            state=SpoolConsumptionState.RECONCILED,
            resolution=SpoolConsumptionResolution.NO_ADJUSTMENT_NEEDED,
            resolved_at=_FINISHED,
        )

        page = client.get(_RECEIPTS, headers=auth_headers)
        detail = client.get(_path(review), headers=auth_headers)

        assert page.status_code == detail.status_code == 200
        assert page.json() == {"items": [detail.json()], "next_cursor": None}
        assert detail.json()["id"] == review.id
        assert detail.json()["reason"] == "provider_unavailable"
        assert detail.json()["can_reconcile"] is True
        assert detail.json()["target_matches_current"] is False
        assert provider_wire.requests == []

    def test_paginates_tied_receipts_inside_one_printer(
        self, client, auth_headers, make_receipt
    ) -> None:
        first = make_receipt(70)
        make_receipt(71)
        second = make_receipt(70)
        third = make_receipt(70)
        expected = [third.id, second.id, first.id]
        params: dict[str, str | int] = {"printer_id": 70, "limit": 1}

        for index, receipt_id in enumerate(expected):
            page = client.get(_RECEIPTS, headers=auth_headers, params=params)
            assert page.status_code == 200, page.text
            assert [item["id"] for item in page.json()["items"]] == [receipt_id]
            cursor = page.json()["next_cursor"]
            if index < len(expected) - 1:
                assert cursor
                params["cursor"] = cursor
            else:
                assert cursor is None

    @pytest.mark.parametrize("kind", ["malformed", "wrong-status"])
    def test_rejects_an_invalid_cursor(
        self, client, auth_headers, make_receipt, kind
    ) -> None:
        make_receipt()
        make_receipt()
        cursor = "!!!"
        if kind == "wrong-status":
            first = client.get(_RECEIPTS, headers=auth_headers, params={"limit": 1})
            assert first.status_code == 200, first.text
            cursor = first.json()["next_cursor"]
            assert cursor

        response = client.get(
            _RECEIPTS, headers=auth_headers, params={"status": "all", "cursor": cursor}
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "spoolman_receipt_cursor_invalid"


class TestReconcileReceipt:
    @pytest.mark.parametrize("resolution", list(SpoolConsumptionResolution))
    def test_records_the_exact_local_resolution(
        self, client, auth_headers, db_session, make_receipt, provider_wire, resolution
    ) -> None:
        runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
        runtime_config.set_spoolman_enabled(db_session, False)
        receipt = make_receipt(
            dispatch_started_at=_FINISHED,
            reason=SpoolConsumptionReason.DISPATCH_OUTCOME_UNKNOWN,
        )
        path = _path(receipt)
        headers = _current_headers(client, path, auth_headers)

        response = client.post(
            f"{path}/reconcile", headers=headers, json={"resolution": resolution.value}
        )

        assert response.status_code == 200, response.text
        result = response.json()
        assert result["state"] == "reconciled"
        assert result["resolution"] == resolution.value
        assert result["resolved_at"]
        assert result["can_reconcile"] is False
        assert result["effect"] == "possible"
        assert result["reason"] == "dispatch_outcome_unknown"
        assert (result["print_job_id"], result["spool_id"], result["grams"]) == (
            receipt.print_job_id,
            receipt.spool_id,
            receipt.grams,
        )
        assert response.headers["ETag"] != headers["If-Match"]
        history = client.get(_RECEIPTS, headers=auth_headers, params={"status": "all"})
        assert history.json()["items"] == [result]
        assert receipt.id is not None
        with get_session_factory().session() as history_session:
            saved = history_session.get_one(SpoolConsumptionReceipt, receipt.id)
            assert saved.resolved_by is not None
            actor = history_session.get_one(User, saved.resolved_by)
            assert actor.username == "test-writer"
            assert saved.resolution is resolution
            assert saved.edit_version == 2
            assert saved.resolved_at == datetime.fromisoformat(
                result["resolved_at"]
            ).replace(tzinfo=None)
        assert provider_wire.requests == []

    @pytest.mark.parametrize("kind", ["epoch", "version", "foreign"])
    def test_rejects_an_invalid_receipt_tag(
        self, client, auth_headers, make_receipt, kind
    ) -> None:
        receipt = make_receipt()
        other = make_receipt()
        path = _path(receipt)
        headers = _current_headers(client, path, auth_headers)
        tag = headers["If-Match"]
        if kind == "epoch":
            invalid = tag.replace(receipt.settings_epoch, "bad-epoch")
        elif kind == "version":
            invalid = tag.replace('-v1"', '-vx"')
        else:
            invalid = _current_headers(client, _path(other), auth_headers)["If-Match"]
        assert invalid != tag

        response = client.post(
            f"{path}/reconcile",
            headers={**auth_headers, "If-Match": invalid},
            json={"resolution": "no_adjustment_needed"},
        )

        assert response.status_code == 412, response.text
        assert _current_headers(client, path, auth_headers) == headers

    def test_refuses_a_tag_from_before_epoch_rotation(
        self, client, auth_headers, db_session, make_receipt
    ) -> None:
        receipt = make_receipt()
        path = _path(receipt)
        before = _current_headers(client, path, auth_headers)
        history = db_session.get_one(LibraryRevision, 1)
        history.epoch = uuid4().hex
        db_session.commit()
        current = _current_headers(client, path, auth_headers)
        assert before != current
        assert (
            before["If-Match"].rsplit("-v", 1)[1]
            == current["If-Match"].rsplit("-v", 1)[1]
        )

        response = client.post(
            f"{path}/reconcile",
            headers=before,
            json={"resolution": "already_accounted"},
        )

        assert response.status_code == 412, response.text
        assert client.get(path, headers=auth_headers).json()["state"] == "needs_review"

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({}, id="missing"),
            pytest.param({"resolution": "deduct"}, id="unsupported"),
            pytest.param(
                {"resolution": "adjusted_externally", "grams": 900}, id="extra"
            ),
        ],
    )
    def test_rejects_an_invalid_resolution(
        self, client, auth_headers, make_receipt, body
    ) -> None:
        path = _path(make_receipt())
        headers = _current_headers(client, path, auth_headers)

        response = client.post(f"{path}/reconcile", headers=headers, json=body)

        assert response.status_code == 422, response.text
        assert _current_headers(client, path, auth_headers) == headers

    def test_conflicts_on_a_current_resolved_receipt(
        self, client, auth_headers, make_receipt
    ) -> None:
        receipt = make_receipt(
            state=SpoolConsumptionState.RECONCILED,
            resolution=SpoolConsumptionResolution.ALREADY_ACCOUNTED,
            resolved_at=_FINISHED,
        )
        path = _path(receipt)
        headers = _current_headers(client, path, auth_headers)

        response = client.post(
            f"{path}/reconcile",
            headers=headers,
            json={"resolution": "adjusted_externally"},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "spoolman_receipt_not_reconcilable"
        assert (
            client.get(path, headers=auth_headers).json()["resolution"]
            == "already_accounted"
        )

    def test_rechecks_admin_authority_before_reconciling(
        self,
        app: FastAPI,
        client: TestClient,
        auth_headers: dict[str, str],
        make_receipt,
        provider_wire: ProviderWire,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        receipt = make_receipt()
        path = _path(receipt)
        headers = _current_headers(client, path, auth_headers)
        revoked = False

        def revoke_after_http_authorization(
            actor: Annotated[User, Depends(require_superuser)],
            if_match: Annotated[str, Header()],
        ) -> EditPrecondition:
            nonlocal revoked
            assert actor.id is not None and actor.is_superuser
            with get_session_factory().session() as session:
                current = session.get_one(User, actor.id)
                current.is_superuser = False
                session.commit()
            revoked = True
            return edit_precondition(if_match=if_match)

        # Insert a concurrent DB change after real HTTP authorization and
        # before the receipt owner runs.
        with monkeypatch.context() as override:
            override.setitem(
                app.dependency_overrides,
                edit_precondition,
                revoke_after_http_authorization,
            )
            response = client.post(
                f"{path}/reconcile",
                headers=headers,
                json={"resolution": "already_accounted"},
            )

        assert revoked
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "admin_required"
        assert receipt.id is not None
        with get_session_factory().session() as session:
            saved = session.get_one(SpoolConsumptionReceipt, receipt.id)
            assert saved.state is SpoolConsumptionState.NEEDS_REVIEW
            assert saved.edit_version == 1
            assert saved.resolved_by is None
        assert provider_wire.requests == []


class TestChooseReceiptSpool:
    @pytest.fixture
    def unknown(self, db_session, make_receipt) -> SpoolConsumptionReceipt:
        """An estimate for a tray whose spool nobody has named."""
        runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
        runtime_config.set_spoolman_enabled(db_session, True)
        runtime_config.set_spoolman_write_enabled(db_session, True)
        return make_receipt(
            spool_id=None,
            feed_key="ams:0:2",
            basis=SpoolConsumptionBasis.ESTIMATED,
            reason=SpoolConsumptionReason.SPOOL_NOT_CHOSEN,
        )

    @pytest.fixture
    def answer(self, db_session) -> dict[str, object]:
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        return {"spool_id": 7, "spool_selection_target": target}

    def test_shows_the_tray_until_its_spool_is_named(
        self, client, auth_headers, unknown
    ) -> None:
        receipt = client.get(_path(unknown), headers=auth_headers).json()

        assert (receipt["spool_id"], receipt["feed_key"], receipt["reason"]) == (
            None,
            "ams:0:2",
            "spool_not_chosen",
        )

    def test_records_the_named_spool(
        self, client, auth_headers, unknown, answer
    ) -> None:
        path = _path(unknown)
        headers = _current_headers(client, path, auth_headers)

        response = client.post(f"{path}/spool", headers=headers, json=answer)

        assert response.status_code == 200, response.text
        saved = response.json()
        assert (saved["spool_id"], saved["feed_key"], saved["reason"]) == (
            7,
            "ams:0:2",
            "interrupted_before_dispatch",
        )
        assert response.headers["ETag"] != headers["If-Match"]

    def test_refuses_a_second_answer(
        self, client, auth_headers, unknown, answer
    ) -> None:
        path = _path(unknown)
        headers = _current_headers(client, path, auth_headers)
        client.post(f"{path}/spool", headers=headers, json=answer)

        stale = client.post(f"{path}/spool", headers=headers, json=answer)
        current = client.post(
            f"{path}/spool",
            headers=_current_headers(client, path, auth_headers),
            json=answer,
        )

        assert (stale.status_code, current.status_code) == (412, 409)
        assert current.json()["detail"] == "spoolman_receipt_spool_known"

    def test_requires_an_administrator(
        self, client, user_headers, unknown, answer
    ) -> None:
        response = client.post(
            f"{_path(unknown)}/spool", headers=user_headers(), json=answer
        )

        assert response.status_code == 403

    def test_can_be_closed_without_naming_a_spool(
        self, client, auth_headers, unknown
    ) -> None:
        path = _path(unknown)

        response = client.post(
            f"{path}/reconcile",
            headers=_current_headers(client, path, auth_headers),
            json={"resolution": "already_accounted"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["spool_id"] is None


class TestInspectOwnership:
    @pytest.fixture
    def change_during_probe(
        self, provider_wire: ProviderWire, monkeypatch: pytest.MonkeyPatch
    ) -> Callable[[Callable[[Session], None]], None]:
        def arrange(change: Callable[[Session], None]) -> None:
            original = provider_wire.request

            def finish_probe(request: httpx.Request) -> httpx.Response:
                response = original(request)
                if request.url.path == "/server/database/item":
                    with get_session_factory().session() as session:
                        change(session)
                        session.commit()
                return response

            provider_wire.allow_inspection = True
            monkeypatch.setattr(provider_wire, "request", finish_probe)

        return arrange

    @pytest.mark.parametrize("purge", [False, True], ids=["soft-deletion", "purge"])
    def test_reports_a_printer_removed_during_probe(
        self,
        client,
        auth_headers,
        integration_enabled,
        selected_printer,
        provider_wire,
        change_during_probe,
        purge: bool,
    ) -> None:
        def remove(session: Session) -> None:
            printer = session.get_one(Printer, selected_printer)
            if purge:
                session.delete(printer)
            else:
                printer.deleted_at = utcnow()

        change_during_probe(remove)
        path = f"/api/v1/spoolman/printers/{selected_printer}/ownership"

        in_flight = client.get(path, headers=auth_headers)
        subsequent = client.get(path, headers=auth_headers)

        assert provider_wire.requests == [
            ("GET", _SELECTED, "/server/info"),
            ("GET", _SELECTED, "/server/spoolman/status"),
            ("GET", _SELECTED, "/server/database/item"),
        ]
        assert subsequent.status_code == 404, subsequent.text
        assert in_flight.status_code == 404, in_flight.text
        assert in_flight.json() == subsequent.json() == {"detail": "printer_not_found"}

    def test_reports_a_printer_edit_during_probe(
        self,
        client,
        auth_headers,
        integration_enabled,
        selected_printer,
        provider_wire,
        change_during_probe,
    ) -> None:
        def edit(session: Session) -> None:
            printer = session.get_one(Printer, selected_printer)
            printer.name = "Renamed during inspection"
            printer.edit_version += 1

        change_during_probe(edit)

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert provider_wire.requests[-1] == ("GET", _SELECTED, "/server/database/item")
        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "unknown"
        assert response.json()["reason"] == "configuration_changed"

    def test_inspects_only_the_requested_printer(
        self,
        client,
        auth_headers,
        integration_enabled,
        selected_printer,
        make_printer,
        provider_wire,
    ) -> None:
        make_printer(moonraker_url=f"http://{_OTHER}")
        provider_wire.allow_inspection = True

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert (
            body["printer_id"],
            body["owner"],
            body["reason"],
            body["active_spool_id"],
        ) == (selected_printer, "printstash", "component_absent", None)
        assert datetime.fromisoformat(body["fresh_until"]) - datetime.fromisoformat(
            body["observed_at"]
        ) == timedelta(seconds=30)
        assert provider_wire.requests == [
            ("GET", _SELECTED, "/server/info"),
            ("GET", _SELECTED, "/server/spoolman/status"),
            ("GET", _SELECTED, "/server/database/item"),
        ]

    def test_masks_provider_failure_details(
        self, client, auth_headers, integration_enabled, selected_printer, provider_wire
    ) -> None:
        provider_wire.allow_inspection = True
        provider_wire.failure_status = 403

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "unknown"
        assert response.json()["reason"] == "provider_permission_denied"
        assert _PRIVATE not in response.text
        assert provider_wire.requests == [("GET", _SELECTED, "/server/info")]

    def test_skips_live_inspection_while_disabled(
        self, client, auth_headers, db_session, selected_printer, provider_wire
    ) -> None:
        runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
        runtime_config.set_spoolman_enabled(db_session, False)

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "disabled"
        assert response.json()["reason"] == "integration_disabled"
        assert provider_wire.requests == []

    def test_reports_a_provider_without_spoolman(
        self, client, auth_headers, integration_enabled, make_printer, provider_wire
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)

        response = client.get(
            f"/api/v1/spoolman/printers/{printer.id}/ownership", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "unknown"
        assert response.json()["reason"] == "provider_unsupported"
        assert provider_wire.requests == []

    @pytest.mark.parametrize(
        ("writes", "owner", "reason"),
        [
            (True, "printstash", "slicer_estimate"),
            (False, "disabled", "write_disabled"),
        ],
    )
    def test_reports_a_printer_that_measures_nothing(
        self,
        client,
        auth_headers,
        db_session,
        integration_enabled,
        make_printer,
        provider_wire,
        writes,
        owner,
        reason,
    ) -> None:
        runtime_config.set_spoolman_write_enabled(db_session, writes)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)

        response = client.get(
            f"/api/v1/spoolman/printers/{printer.id}/ownership", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == owner
        assert response.json()["reason"] == reason
        assert provider_wire.requests == []

    def test_reports_spoolman_without_an_address(
        self, client, auth_headers, db_session, selected_printer, provider_wire
    ) -> None:
        runtime_config.set_spoolman_enabled(db_session, True)

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "unknown"
        assert response.json()["reason"] == "not_configured"
        assert provider_wire.requests == []

    def test_leaves_consumption_to_spoolman_while_writes_are_off(
        self, client, auth_headers, db_session, selected_printer, provider_wire
    ) -> None:
        runtime_config.set_spoolman_config(db_session, base_url=_SPOOLMAN)
        runtime_config.set_spoolman_enabled(db_session, True)
        provider_wire.allow_inspection = True

        response = client.get(
            f"/api/v1/spoolman/printers/{selected_printer}/ownership",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["owner"] == "disabled"
        assert response.json()["reason"] == "write_disabled"
