"""A queue and its dispatcher use the capabilities of their own printer clients."""

import asyncio
from dataclasses import replace

import pytest
from printstash_core.printers import Capability, PrintArtifactFormat
from pydantic import SecretStr
from sqlmodel import select

from app.core.config import settings
from app.db.models import (
    FileRevisionStatus,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import MONITORING_PROVIDERS
from app.modules.printing import printer_jobs, printer_provider
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_file, build_model, build_printer
from tests.fakes.ready_printer import ReadyPrinter


def _registry(*, binary_only=False):
    base = printer_provider.MoonrakerProvider

    class RestrictedPrinter(base):
        capabilities = (
            replace(
                base.capabilities,
                accepted_print_formats=frozenset({PrintArtifactFormat.BGCODE_BINARY}),
            )
            if binary_only
            else replace(
                base.capabilities,
                supported=base.capabilities.supported - {Capability.START},
            )
        )

        @classmethod
        def from_config(cls, config):
            raise AssertionError("an incompatible printer was contacted")

    return printer_provider.PrinterProviderRegistry(
        {**printer_provider.PROVIDERS, PrinterProvider.MOONRAKER: RestrictedPrinter}
    )


def _queue(client, headers, artifact):
    response = client.post(
        "/api/v1/fleet/queue",
        headers=headers,
        json={"file_id": artifact.id, "strategy": "least_busy"},
    )
    assert response.status_code == 201, response.text
    return response.json()


class TestFleetProviders:
    @pytest.mark.parametrize("provider", list(MONITORING_PROVIDERS))
    def test_scopes_writes(self, db_session, provider, monkeypatch):
        printer = build_printer(db_session, provider=provider)
        registry = printer_provider.build_provider_registry()
        field = (
            "creality_url"
            if provider == PrinterProvider.CREALITY_LAN
            else f"{provider.value}_url"
        )
        base_url = getattr(printer, field)
        key = f"{provider.value}:{printer.id}:{base_url}"
        assert not registry(printer).capabilities.can_start
        monkeypatch.setitem(
            settings.frozen.native_printer_queues,
            key,
            SecretStr("id:key" if provider == PrinterProvider.ULTIMAKER else "enabled"),
        )
        caps = registry(printer).capabilities
        assert caps.can_start and caps.can_upload
        assert caps.can_pause and caps.can_resume and caps.can_cancel
        assert not caps.can_send_gcode
        assert caps.accepts_format(PrintArtifactFormat.GCODE_TEXT)
        assert not caps.accepts_format(PrintArtifactFormat.BGCODE_BINARY)
        assert not registry(
            build_printer(db_session, provider=provider)
        ).capabilities.can_start
        setattr(printer, field, base_url.replace("://", "://other-"))
        assert not registry(printer).capabilities.can_start

    def test_checks_the_default_against_the_serving_registry(
        self, client, auth_headers, db_session
    ):
        printer = build_printer(db_session)
        initial = client.app.state.printer_provider_registry
        try:
            client.app.state.printer_provider_registry = _registry()
            response = client.patch(
                f"/api/v1/fleet/printers/{printer.id}/routing",
                headers=auth_headers,
                json={"is_default": True},
            )
        finally:
            client.app.state.printer_provider_registry = initial

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "default_printer_conflict"
        db_session.refresh(printer)
        assert not printer.is_default

    @pytest.mark.parametrize(
        "provider", sorted(MONITORING_PROVIDERS), ids=lambda p: p.value
    )
    def test_preserves_the_dispatch_default_when_a_monitor_is_requested(
        self, client, auth_headers, db_session, provider
    ):
        default = build_printer(db_session, is_default=True)
        monitor = build_printer(db_session, provider=provider)

        response = client.patch(
            f"/api/v1/fleet/printers/{monitor.id}/routing",
            headers=auth_headers,
            json={"is_default": True, "drain_mode": True},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "default_printer_conflict"
        db_session.refresh(default)
        db_session.refresh(monitor)
        assert default.is_default
        assert not monitor.is_default
        assert not monitor.drain_mode

    def test_allows_clearing_a_legacy_monitor_default(
        self, client, auth_headers, db_session
    ):
        monitor = build_printer(
            db_session, provider=PrinterProvider.DUET, is_default=True
        )

        response = client.patch(
            f"/api/v1/fleet/printers/{monitor.id}/routing",
            headers=auth_headers,
            json={"is_default": False},
        )

        assert response.status_code == 200, response.text
        db_session.refresh(monitor)
        assert not monitor.is_default

    @pytest.mark.parametrize(
        "provider", sorted(MONITORING_PROVIDERS), ids=lambda p: p.value
    )
    def test_refuses_to_queue_directly_on_a_monitor(
        self, client, auth_headers, db_session, provider
    ) -> None:
        monitor = build_printer(db_session, provider=provider)
        artifact = a_gcode_artifact(db_session)

        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": monitor.id,
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "artifact_format_not_supported"
        assert not db_session.exec(select(PrintJob)).all()

    @pytest.mark.parametrize(
        "provider", sorted(MONITORING_PROVIDERS), ids=lambda p: p.value
    )
    def test_refuses_to_move_a_queued_job_to_a_monitor(
        self, client, auth_headers, db_session, provider
    ) -> None:
        printer = build_printer(db_session)
        monitor = build_printer(db_session, provider=provider)
        job = _queue(client, auth_headers, a_gcode_artifact(db_session))

        response = client.patch(
            f"/api/v1/fleet/queue/{job['id']}",
            headers=auth_headers,
            json={
                "expected_updated_at": job["updated_at"],
                "strategy": "manual",
                "printer_id": monitor.id,
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "artifact_format_not_supported"
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job["id"]).printer_id == printer.id

    @pytest.mark.parametrize(
        ("binary_only", "reason"),
        [(False, "no_eligible_printer"), (True, "no_format_compatible_printer")],
    )
    def test_routes_using_the_serving_registry(
        self, client, auth_headers, db_session, binary_only, reason
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        artifact = a_gcode_artifact(db_session)
        initial = client.app.state.printer_provider_registry
        try:
            client.app.state.printer_provider_registry = _registry(
                binary_only=binary_only
            )
            blocked = _queue(client, auth_headers, artifact)
        finally:
            client.app.state.printer_provider_registry = initial

        assert blocked["printer_id"] is None
        assert blocked["blocked_reason"] == reason
        assert _queue(client, auth_headers, artifact)["printer_id"] == printer.id

    def test_lists_only_options_the_serving_provider_can_print(
        self, client, auth_headers, db_session
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        model = build_model(db_session)
        build_file(
            db_session,
            model,
            filename="candidate.gcode",
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={"filament_cost": 3},
        )
        initial = client.app.state.printer_provider_registry
        try:
            client.app.state.printer_provider_registry = _registry()
            response = client.get(
                f"/api/v1/fleet/models/{model.id}/print-options",
                params={"printer_id": printer.id},
                headers=auth_headers,
            )
        finally:
            client.app.state.printer_provider_registry = initial

        assert response.status_code == 200, response.text
        assert response.json()["options"] == []
        assert response.json()["excluded"] == {"format_unsupported": 1}

    @pytest.mark.parametrize("wrapped", [False, True])
    def test_rechecks_eligibility_before_claiming_the_queue(
        self, client, auth_headers, db_session, wrapped
    ):
        printer = build_printer(db_session, status=PrinterStatus.READY)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        get_backend().write_bytes(b"G28\n", artifact.path)
        queued = _queue(client, auth_headers, artifact)
        assert queued["printer_id"] == printer.id

        registry = _registry()
        dispatch = (
            printer_jobs.dispatch_next(
                lambda row: registry(row), capabilities=registry.capabilities
            )
            if wrapped
            else printer_jobs.dispatch_next(registry)
        )
        assert asyncio.run(dispatch) is None

        db_session.expire_all()
        saved = db_session.get(PrintJob, queued["id"])
        assert saved.state == PrintJobState.QUEUED
        assert saved.blocked_reason == "no_eligible_printer"
        assert not db_session.exec(select(PrinterDispatchLease)).all()

    def test_preserves_the_manual_target_until_its_format_returns(
        self, client, auth_headers, db_session
    ):
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        get_backend().write_bytes(b"G28\n", artifact.path)
        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )
        assert response.status_code == 201, response.text
        job_id = response.json()["id"]

        assert (
            asyncio.run(printer_jobs.dispatch_next(_registry(binary_only=True))) is None
        )

        db_session.expire_all()
        saved = db_session.get_one(PrintJob, job_id)
        assert saved.state == PrintJobState.QUEUED
        assert saved.blocked_reason == "artifact_format_not_supported"
        assert (saved.printer_id, saved.printer_name) == (printer.id, printer.name)
        assert not db_session.exec(select(PrinterDispatchLease)).all()
        self._dispatch_once(db_session, job_id, printer)

    @pytest.mark.parametrize("status", [PrinterStatus.READY, PrinterStatus.OFFLINE])
    def test_routes_around_an_unregistered_provider(
        self, client, auth_headers, db_session, status, monkeypatch
    ):
        missing = build_printer(
            db_session, provider=PrinterProvider.OCTOPRINT, status=status
        )
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        get_backend().write_bytes(b"G28\n", artifact.path)
        registry = printer_provider.PrinterProviderRegistry(
            {PrinterProvider.MOONRAKER: printer_provider.MoonrakerProvider}
        )
        monkeypatch.setattr(client.app.state, "printer_provider_registry", registry)
        queued = _queue(client, auth_headers, artifact)
        assert queued["printer_id"] == printer.id
        manual = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": missing.id,
            },
        )
        assert manual.status_code == 400
        assert manual.json()["detail"] == "unknown_provider"
        self._dispatch_once(db_session, queued["id"], printer, registry)

    @staticmethod
    def _dispatch_once(db_session, job_id, printer, registry=None):
        build = ReadyPrinter(registry or printer_provider.build_provider_registry())
        assert asyncio.run(printer_jobs.dispatch_next(build)) == job_id
        db_session.expire_all()
        saved = db_session.get_one(PrintJob, job_id)
        assert saved.state == PrintJobState.STARTED
        assert saved.printer_id == printer.id
        assert build.contacted == [printer.id]
        build.client.start.assert_awaited_once_with(saved.remote_filename)
