"""Workshop Fleet reads with separate printer, job and Library permissions."""

import asyncio
from datetime import datetime, timedelta

import pytest

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    FeedHoldReason,
    JobPriority,
    OperatorGateState,
    PrinterRole,
    PrinterStatus,
    PrintJobState,
)
from app.modules.printing.printer_hub import LivePrintObservation
from tests._statements import StatementLog
from tests.factories import build_collection, build_file, build_model, build_print_job


class TestFleetOverview:
    def test_overview_redacts_private_models(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        model = build_model(
            db_session, name="Private design", collection_id=collection.id
        )
        artifact = build_file(db_session, model, filename="private-design.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        assert response.json()["attention"][0]["job"] == {
            "id": job.id,
            "state": "queued",
            "model": None,
        }
        assert "private-design" not in response.text
        assert "Private design" not in response.text

    def test_focus_respects_current_collection_authority(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        model = build_model(
            db_session, name="Private design", collection_id=collection.id
        )
        artifact = build_file(db_session, model, filename="private-design.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}", headers=headers_for(viewer)
        )

        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (PrinterRole.VIEW, ["error", "paused"]),
            (PrinterRole.PRINT, ["error", "paused", "pending_release", "blocked"]),
            (
                PrinterRole.CONTROL,
                [
                    "dispatch_outcome_unknown",
                    "error",
                    "paused",
                    "pending_release",
                    "blocked",
                ],
            ),
        ],
    )
    def test_overview_matches_printer_action_roles(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        role,
        expected,
    ):
        viewer = make_user()
        printer = make_printer(status=PrinterStatus.PAUSED)
        errored = make_printer(status=PrinterStatus.ERROR)
        make_printer(status=PrinterStatus.ERROR)
        grant_printer_role(viewer, printer, role)
        grant_printer_role(viewer, errored, role)
        model = build_model(db_session)
        artifact = build_file(db_session, model)
        build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
        )
        build_print_job(db_session, artifact, blocked_reason="no_eligible_printer")

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        assert [row["kind"] for row in response.json()["attention"]] == expected
        assert {row["printer"]["id"] for row in response.json()["attention"]} == {
            printer.id,
            errored.id,
        }

    @pytest.mark.parametrize("deleted", [None, "file", "model"])
    def test_overview_resolves_only_live_authorized_model_references(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        grant_role,
        make_model_cover,
        deleted,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        grant_role(viewer, collection, CollectionRole.VIEW, include_descendants=True)
        child = build_collection(db_session, "Child", parent=collection)
        model = build_model(
            db_session,
            name="Shared cover",
            collection=child,
            trashed=deleted == "model",
        )
        make_model_cover(model, filename="cover.webp")
        artifact = build_file(db_session, model, trashed=deleted == "file")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        expected = (
            None
            if deleted
            else {
                "id": model.id,
                "name": model.name,
                "thumbnail_url": f"/api/v1/models/{model.id}/cover/content?v=cover.webp&size=thumbnail",
            }
        )
        assert response.json()["attention"][0]["job"] == {
            "id": job.id,
            "state": "queued",
            "model": expected,
        }

    def test_overview_selects_next_assigned_entry(
        self,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        timestamp = utcnow()
        build_print_job(db_session, artifact, printer=printer, queue_position=1)
        first = build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.RUSH,
            queue_position=2,
            created_at=timestamp,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.RUSH,
            queue_position=2,
            created_at=timestamp,
        )
        build_print_job(
            db_session, artifact, priority=JobPriority.RUSH, queue_position=1
        )

        body = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        assert body["running"][0]["next_job"]["id"] == first.id

    def test_overview_bounds_visible_sections(
        self,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        timestamp = utcnow()
        artifact = build_file(db_session, build_model(db_session))
        running = [
            make_printer(status=PrinterStatus.PRINTING, updated_at=timestamp)
            for _ in range(7)
        ]
        blocked = [
            build_print_job(
                db_session,
                artifact,
                printer=running[0],
                blocked_reason="printer_busy",
                updated_at=timestamp,
            )
            for _ in range(7)
        ]
        endpoint = "/api/v1/fleet/overview"
        with StatementLog().recording() as before:
            initial = client.get(endpoint, headers=auth_headers).json()
        for _ in range(25):
            build_print_job(
                db_session, artifact, state=PrintJobState.COMPLETED, printer=running[0]
            )
        with StatementLog().recording() as after:
            loaded = client.get(endpoint, headers=auth_headers).json()

        assert loaded == initial
        assert [row["printer"]["id"] for row in loaded["running"]] == [
            row.id for row in running[:6]
        ]
        assert [row["job"]["id"] for row in loaded["attention"]] == [
            row.id for row in blocked[:0:-1]
        ]
        assert after.count == before.count
        assert after.max_bound_parameters == before.max_bound_parameters

    def test_overview_keeps_unobserved_telemetry_null(
        self,
        app,
        client,
        make_printer,
        auth_headers,
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        app.state.printer_hub.snapshots[printer.id] = {
            "print_stats": {
                "state": "printing",
                "filename": "old.gcode",
                "remaining_minutes": 5,
            },
            "virtual_sdcard": {"progress": 0.32},
        }
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["observed_at"] is None
        assert row["progress"] is None
        assert row["estimated_finish_at"] is None
        assert row["current_job"] is None

    def test_overview_anchors_provider_estimate_at_observation(
        self,
        app,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        printer = make_printer()
        artifact = build_file(db_session, build_model(db_session), filename="run.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 4,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._handle_status(printer.id, {"extruder": {"temperature": 200}})

        asyncio.run(report())
        observation = hub.live_print_observations[printer.id]
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["current_job"]["id"] == job.id
        assert row["progress"] == 0.3
        assert datetime.fromisoformat(row["estimated_finish_at"]) == (
            observation.observed_at + timedelta(minutes=4)
        )

    def test_overview_expires_estimate_when_run_changes(
        self,
        app,
        client,
        make_printer,
        auth_headers,
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "same.gcode",
                        "run_id": "previous",
                        "remaining_minutes": 4,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "same.gcode",
                        "run_id": "next",
                    },
                },
            )

        asyncio.run(report())

        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["progress"] is None
        assert row["estimated_finish_at"] is None

    @pytest.mark.parametrize(
        ("state", "role", "options", "visible"),
        [
            (
                PrintJobState.COMPLETED,
                PrinterRole.PRINT,
                {"operator_gate_state": OperatorGateState.PENDING},
                True,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.CONTROL,
                {"error": "dispatch_outcome_unknown"},
                True,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.PRINT,
                {"error": "dispatch_outcome_unknown"},
                False,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.CONTROL,
                {"error": "operator_confirmed_not_printed"},
                False,
            ),
            (
                PrintJobState.COMPLETED,
                PrinterRole.VIEW,
                {"operator_gate_state": OperatorGateState.PENDING},
                False,
            ),
            (
                PrintJobState.QUEUED,
                PrinterRole.PRINT,
                {"blocked_reason": "printer_busy"},
                True,
            ),
            (PrintJobState.QUEUED, PrinterRole.PRINT, {}, False),
        ],
    )
    def test_queue_focus_only_returns_actionable_job(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        grant_role,
        state,
        role,
        options,
        visible,
    ):
        member = make_user()
        printer = make_printer()
        grant_printer_role(member, printer, role)
        collection = build_collection(db_session)
        grant_role(member, collection, CollectionRole.VIEW)
        artifact = build_file(
            db_session, build_model(db_session, collection_id=collection.id)
        )
        target = build_print_job(
            db_session, artifact, printer=printer, state=state, **options
        )
        build_print_job(db_session, artifact, printer=printer)

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={target.id}&history_limit=0",
            headers=headers_for(member),
        )

        assert response.status_code == 200
        assert [job["id"] for job in response.json()] == (
            [target.id] if visible else []
        )

    @pytest.mark.parametrize(
        "focus", ["0", "-1", "invalid", "2147483648", "9223372036854775808"]
    )
    def test_queue_focus_validates_identity(self, client, auth_headers, focus):
        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={focus}", headers=auth_headers
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        "endpoint", ["/api/v1/fleet/overview", "/api/v1/inbox/attention"]
    )
    def test_overview_requires_authentication(self, client, endpoint):
        assert client.get(endpoint).status_code == 401

    @pytest.mark.parametrize("remaining_minutes", [None, -1, "8", True, float("inf")])
    def test_overview_clears_an_invalid_estimate(
        self, app, client, make_printer, auth_headers, remaining_minutes
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                },
            )
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"remaining_minutes": remaining_minutes},
                },
            )

        asyncio.run(report())
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["estimated_finish_at"] is None

    def test_overview_drops_telemetry_after_reconnection(
        self, app, client, make_printer, auth_headers
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._provider_offline(printer.id, "connection_lost")
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": "printing", "filename": "run.gcode"},
                },
            )

        asyncio.run(report())
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["progress"] is None
        assert row["estimated_finish_at"] is None

    def test_overview_reports_empty_vault(self, client, auth_headers):
        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.json() == {
            "has_printers": False,
            "attention": [],
            "running": [],
        }

    def test_overview_focuses_an_admins_unassigned_blocked_job(
        self,
        client,
        db_session,
        auth_headers,
        make_user,
        headers_for,
    ):
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, blocked_reason="no_eligible_printer"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}", headers=auth_headers
        )

        assert [row["id"] for row in response.json()] == [job.id]
        restricted = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}",
            headers=headers_for(make_user()),
        )
        assert restricted.json() == []

    @pytest.mark.parametrize("role", [PrinterRole.VIEW, PrinterRole.PRINT])
    def test_overview_exposes_printer_telemetry_without_private_job_metadata(
        self,
        app,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, role)
        collection = build_collection(db_session)
        model = build_model(db_session, name="Private design", collection=collection)
        artifact = build_file(db_session, model, filename="private-design.gcode")
        current = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            provider_job_id="current-run",
        )
        upcoming = build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="next-private.gcode",
            provider_job_id="future-run",
        )
        hub = app.state.printer_hub

        asyncio.run(
            hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "private-design.gcode",
                        "run_id": "current-run",
                        "remaining_minutes": 5,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
        )
        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        row = response.json()["running"][0]
        assert row["progress"] == 0.3
        assert row["current_job"] == (
            {"id": current.id, "state": "printing", "model": None}
            if role is PrinterRole.PRINT
            else None
        )
        assert row["next_job"] == (
            {"id": upcoming.id, "state": "queued", "model": None}
            if role is PrinterRole.PRINT
            else None
        )
        assert "private-design" not in response.text
        assert "Private design" not in response.text

    def test_overview_surfaces_material_feed_holds(
        self, client, db_session, make_printer, auth_headers
    ):
        printer = make_printer()
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, printer=printer, hold_reason=FeedHoldReason.SLOT_EMPTY
        )

        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.status_code == 200
        assert [
            (row["kind"], row["job"]["id"]) for row in response.json()["attention"]
        ] == [("blocked", job.id)]

    @pytest.mark.parametrize(
        ("status", "reason"),
        [
            (PrinterStatus.PRINTING, "printer_unavailable"),
            (PrinterStatus.PAUSED, "default_printer_unavailable"),
        ],
    )
    def test_overview_keeps_routine_waiting_in_next(
        self, client, db_session, make_printer, auth_headers, status, reason
    ):
        printer = make_printer(status=status)
        artifact = build_file(db_session, build_model(db_session))
        waiting = build_print_job(
            db_session, artifact, printer=printer, blocked_reason=reason
        )

        overview = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        assert overview["running"][0]["next_job"]["id"] == waiting.id
        assert all(row["kind"] != "blocked" for row in overview["attention"])

    def test_queue_focus_excludes_routine_waiting(
        self, client, db_session, make_printer, auth_headers
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        waiting = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_unavailable"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={waiting.id}", headers=auth_headers
        )

        assert response.json() == []

    def test_overview_excludes_observations_after_controller_shutdown(
        self, app, client, make_printer, auth_headers
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                },
            )
            await hub._handle_status(printer.id, {"webhooks": {"state": "shutdown"}})

        asyncio.run(report())
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["observed_at"] is None
        assert row["estimated_finish_at"] is None
        assert row["current_job"] is None

    def test_overview_rejects_an_observed_job_owned_by_another_printer(
        self, app, client, db_session, make_printer, auth_headers
    ):
        old = make_printer(status=PrinterStatus.PRINTING)
        current = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, printer=current, state=PrintJobState.PRINTING
        )
        app.state.printer_hub.live_print_observations[old.id] = LivePrintObservation(
            status=PrinterStatus.PRINTING,
            job_id=job.id,
            observed_at=utcnow(),
            progress=0.25,
            estimated_finish_at=None,
        )

        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.status_code == 200
        assert [row["current_job"] for row in response.json()["running"]] == [
            None,
            None,
        ]
