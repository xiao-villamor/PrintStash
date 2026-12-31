"""An assistant reads the fleet and its filament, then plans and queues a batch.

Every call goes through OAuth, the MCP protocol and the real API. A plan must leave
no trace, a retry must not double a production run, and neither may reach a printer
or a Spoolman inventory its user or its OAuth grant does not cover.
"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    File,
    PrintBatch,
    Printer,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    User,
)
from app.modules.printing import spool_levels
from tests.e2e.mcp_helpers import mcp_caller
from tests.factories import (
    build_collection,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    build_system_config,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.printable import build_free_printer, build_printable
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server

READ = ("printers:read",)
QUEUE = ("printers:queue",)


@dataclass
class Workshop:
    user: User
    printer: Printer
    artifact: File

    def batch(self, **changes):
        start = {"mode": "at_time", "at": (utcnow() + timedelta(hours=8)).isoformat()}
        return {
            "file_id": self.artifact.id,
            "printer_id": self.printer.id,
            "quantity": 20,
            "start": start,
        } | changes


@pytest.fixture
def tool(api, e2e_db, monkeypatch):
    return mcp_caller(e2e_db, monkeypatch)


@pytest.fixture
def workshop(e2e_db):
    user = build_user(e2e_db, "night-operator")
    collection = build_collection(e2e_db, "Production")
    grant_collection_role(e2e_db, user, collection, CollectionRole.EDIT)
    printer = build_free_printer(e2e_db)
    grant_printer_role(e2e_db, user, printer, PrinterRole.PRINT)
    artifact = build_printable(
        e2e_db, build_model(e2e_db, "Hook", collection=collection)
    )
    return Workshop(user, printer, artifact)


@pytest.fixture
def spoolman(e2e_db):
    app, state = create_app(print_seconds=600)
    state.spools = {
        number: {
            "id": number,
            "remaining_weight": left,
            "used_weight": None if left is None else 1000.0 - left,
            "filament": {"id": filament, "name": name, "material": "PLA"},
        }
        for number, left, filament, name in (
            (1, 100.0, 10, "Black"),
            (2, 900.0, 10, "Black"),
            (3, 50.0, 20, "White"),
            (4, None, 30, "Red"),
        )
    }
    server = start_server(app)
    config = build_system_config(
        e2e_db, spoolman_enabled=True, spoolman_base_url=f"{server.base_url}/spoolman"
    )
    config.spoolman_api_key = "spoolman-secret"
    e2e_db.add(config)
    e2e_db.commit()
    spool_levels.reset_cache()
    yield state
    spool_levels.reset_cache()
    server.stop()


def _refused(result, status):
    assert result["isError"], result
    assert str(status) in result["content"][0]["text"]


@pytest.mark.asyncio
class TestFleetOverview:
    async def test_reports_only_granted_printers(self, tool, workshop, e2e_db):
        running = build_printer(e2e_db, "Mine", status=PrinterStatus.PRINTING)
        grant_printer_role(e2e_db, workshop.user, running, PrinterRole.VIEW)
        build_printer(e2e_db, "Private", status=PrinterStatus.ERROR)

        result = await tool("get_fleet_overview", user=workshop.user, scopes=READ)

        overview = result["structuredContent"]
        assert [row["printer"]["name"] for row in overview["running"]] == ["Mine"]
        assert overview["attention"] == []
        assert overview["running"][0]["progress"] is None

    async def test_names_the_model_of_a_blocked_job(self, tool, workshop, e2e_db):
        build_print_job(
            e2e_db,
            workshop.artifact,
            printer=workshop.printer,
            blocked_reason="no_material_compatible_printer",
        )

        result = await tool("get_fleet_overview", user=workshop.user, scopes=READ)

        [item] = result["structuredContent"]["attention"]
        assert item["job"]["model"] == {
            "id": workshop.artifact.model_id,
            "name": "Hook",
        }

    async def test_needs_the_printer_grant(self, tool, workshop):
        result = await tool(
            "get_fleet_overview", user=workshop.user, scopes=("read", "edit")
        )

        _refused(result, 403)


@pytest.mark.asyncio
class TestLoadedFilament:
    @pytest.fixture
    def loaded(self, workshop, e2e_db):
        for key, spool, filament in (("a", 1, 10), ("b", 2, 10), ("c", 4, 30)):
            build_material_slot(
                e2e_db,
                workshop.printer,
                slot_key=key,
                spool_id=spool,
                spool_filament_id=filament,
            )
        return workshop

    async def test_lists_low_slots_before_unknown_ones(self, tool, loaded, spoolman):
        result = await tool(
            "get_loaded_filament", user=loaded.user, scopes=READ, only_low=True
        )

        stock = result["structuredContent"]
        assert stock["spoolman"] == "available"
        assert [(row["level"], row["spool_id"]) for row in stock["slots"]] == [
            ("low", 1),
            ("unknown", None),
            ("unknown", 4),
        ]
        assert stock["counts"] == {"low": 1, "unknown": 2, "ok": 1}

    async def test_reports_unknown_amounts_without_spoolman(self, tool, loaded):
        result = await tool("get_loaded_filament", user=loaded.user, scopes=READ)

        stock = result["structuredContent"]
        assert stock["spoolman"] == "not_configured"
        assert {row["level"] for row in stock["slots"]} == {"unknown"}

    async def test_hides_printers_without_a_grant(self, tool, loaded, spoolman, e2e_db):
        stranger = build_user(e2e_db, "stranger")

        result = await tool("get_loaded_filament", user=stranger, scopes=READ)

        assert result["structuredContent"]["slots"] == []


@pytest.mark.asyncio
class TestFilamentInventory:
    async def test_lists_what_to_reorder(self, tool, spoolman, e2e_db):
        admin = build_user(e2e_db, "buyer", superuser=True)

        result = await tool(
            "get_filament_inventory", user=admin, scopes=("admin",), only_reorder=True
        )

        stock = result["structuredContent"]
        assert [(row["level"], row["name"]) for row in stock["filaments"]] == [
            ("low", "White"),
            ("unknown", "Red"),
        ]
        assert "spoolman-secret" not in str(result)
        assert "selection_target" not in str(result)

    async def test_pages_through_the_filaments(self, tool, spoolman, e2e_db):
        admin = build_user(e2e_db, "buyer", superuser=True)

        result = await tool(
            "get_filament_inventory", user=admin, scopes=("admin",), limit=1, offset=2
        )

        stock = result["structuredContent"]
        assert (stock["total"], [row["name"] for row in stock["filaments"]]) == (
            3,
            ["Black"],
        )

    async def test_lists_nothing_while_spoolman_is_off(self, tool, e2e_db):
        admin = build_user(e2e_db, "buyer", superuser=True)

        result = await tool("get_filament_inventory", user=admin, scopes=("admin",))

        assert result["structuredContent"]["filaments"] == []

    async def test_an_outage_is_not_an_empty_inventory(self, tool, e2e_db):
        admin = build_user(e2e_db, "buyer", superuser=True)
        build_system_config(
            e2e_db, spoolman_enabled=True, spoolman_base_url="http://127.0.0.1:9"
        )

        result = await tool("get_filament_inventory", user=admin, scopes=("admin",))

        _refused(result, 503)

    async def test_printer_access_does_not_open_the_inventory(self, tool, e2e_db):
        admin = build_user(e2e_db, "buyer", superuser=True)

        result = await tool("get_filament_inventory", user=admin, scopes=READ)

        _refused(result, 403)


@pytest.mark.asyncio
class TestPrintBatch:
    async def test_plans_twenty_copies_overnight(self, tool, workshop):
        request = workshop.batch()

        result = await tool(
            "plan_print_batch", user=workshop.user, scopes=READ, **request
        )

        plan = result["structuredContent"]
        assert plan["total_print_time_s"] == 20 * 3600
        assert plan["total_filament_g"] == 400
        assert plan["printer"]["name"] == "Workhorse"
        assert plan["start_at"] is not None

    async def test_a_plan_queues_nothing(self, tool, workshop, e2e_db):
        result = await tool(
            "plan_print_batch", user=workshop.user, scopes=READ, **workshop.batch()
        )

        assert not result.get("isError"), result
        assert e2e_db.exec(select(PrintBatch)).all() == []
        assert e2e_db.exec(select(PrintJob)).all() == []

    async def test_queues_every_copy_for_the_agreed_time(self, tool, workshop, e2e_db):
        plan = await tool(
            "plan_print_batch", user=workshop.user, scopes=READ, **workshop.batch()
        )
        start = {"mode": "at_time", "at": plan["structuredContent"]["start_at"]}

        result = await tool(
            "queue_print_batch",
            user=workshop.user,
            scopes=QUEUE,
            request_id=str(uuid4()),
            **workshop.batch(start=start),
        )

        batch = result["structuredContent"]
        assert [copy["copy_index"] for copy in batch["copies"]] == list(range(1, 21))
        assert {copy["scheduled_start_at"] for copy in batch["copies"]} == {start["at"]}
        assert len(e2e_db.exec(select(PrintJob)).all()) == 20

    async def test_a_retry_returns_the_same_batch(self, tool, workshop, e2e_db):
        request = workshop.batch(quantity=3) | {"request_id": str(uuid4())}

        first = await tool(
            "queue_print_batch", user=workshop.user, scopes=QUEUE, **request
        )
        again = await tool(
            "queue_print_batch", user=workshop.user, scopes=QUEUE, **request
        )

        assert first["structuredContent"] == again["structuredContent"]
        assert len(e2e_db.exec(select(PrintJob)).all()) == 3

    async def test_refuses_a_reused_request_with_another_quantity(
        self, tool, workshop, e2e_db
    ):
        request = workshop.batch(quantity=2) | {"request_id": str(uuid4())}
        await tool("queue_print_batch", user=workshop.user, scopes=QUEUE, **request)

        changed = await tool(
            "queue_print_batch",
            user=workshop.user,
            scopes=QUEUE,
            **(request | {"quantity": 5}),
        )

        _refused(changed, 409)
        assert len(e2e_db.exec(select(PrintJob)).all()) == 2

    async def test_reading_printers_does_not_allow_queueing(
        self, tool, workshop, e2e_db
    ):
        result = await tool(
            "queue_print_batch",
            user=workshop.user,
            scopes=READ,
            request_id=str(uuid4()),
            **workshop.batch(),
        )

        _refused(result, 403)
        assert e2e_db.exec(select(PrintJob)).all() == []

    async def test_an_administrator_spreads_copies_over_the_fleet(
        self, tool, workshop, e2e_db
    ):
        build_free_printer(e2e_db, "Second")
        admin = build_user(e2e_db, "manager", superuser=True)

        result = await tool(
            "queue_print_batch",
            user=admin,
            scopes=QUEUE,
            request_id=str(uuid4()),
            **workshop.batch(printer_id=None, quantity=2),
        )

        copies = result["structuredContent"]["copies"]
        assert len({copy["printer_id"] for copy in copies}) == 2

    async def test_a_member_cannot_spread_copies_over_the_fleet(self, tool, workshop):
        result = await tool(
            "queue_print_batch",
            user=workshop.user,
            scopes=QUEUE,
            request_id=str(uuid4()),
            **workshop.batch(printer_id=None),
        )

        _refused(result, 403)

    async def test_refuses_a_printer_together_with_a_group(self, tool, workshop):
        result = await tool(
            "plan_print_batch",
            user=workshop.user,
            scopes=READ,
            **workshop.batch(target_group="Farm"),
        )

        assert result["isError"]
        assert "not both" in result["content"][0]["text"]
