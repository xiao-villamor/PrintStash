"""A restored backup never sends a print to a printer on its own.

The backup still lists a job as queued after that job has printed. Two emulated
printers on loopback record every upload and start, so these flows prove what
left PrintStash rather than what its database says.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import PrinterStatus, PrintJob, PrintJobState, SystemConfig
from app.modules.backups.backup.creation import create_backup
from app.modules.printing.jobs import wake_dispatch
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._jobs import settle
from tests.factories import (
    build_file,
    build_metadata,
    build_model,
    build_printer,
    build_system_config,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.fleet_dispatch_process import environment_for
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server

UPLOAD = "/server/files/upload"
START = "/printer/print/start"
RESTORED = "restored_from_backup"


@dataclass
class Farm:
    printer_ids: list[int] = field(default_factory=list)
    printers: list[MockState] = field(default_factory=list)
    commands: list[tuple[int, str]] = field(default_factory=list)
    spoolman_url: str = ""


@pytest.fixture
def farm(e2e_db: Session, superuser_headers) -> Iterator[Farm]:
    result = Farm()
    with ExitStack() as stack:
        for index in range(2):
            app, state = create_app(print_seconds=600)

            @app.middleware("http")
            async def record(request, call_next, index=index):
                if request.url.path in (UPLOAD, START):
                    result.commands.append((index, request.url.path))
                return await call_next(request)

            server = start_server(app)
            stack.callback(server.stop)
            printer = build_printer(
                e2e_db,
                name=f"Farm printer {index}",
                moonraker_url=server.base_url,
                status=PrinterStatus.READY,
            )
            assert printer.id is not None
            result.printer_ids.append(printer.id)
            result.printers.append(state)
            result.spoolman_url = result.spoolman_url or f"{server.base_url}/spoolman"
        yield result


@pytest.fixture
def artifact_id(e2e_db: Session, farm: Farm) -> int:
    content = b"; filament used [g] = 6\nG28\n"
    artifact = build_file(
        e2e_db,
        build_model(e2e_db, "Restored plate"),
        filename="plate.gcode",
        path=get_backend().blob_key("restored-plate", 1, "plate.gcode"),
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    get_backend().write_bytes(content, artifact.path)
    build_metadata(
        e2e_db,
        artifact,
        filament_weight_g=6,
        material_type="PLA",
        nozzle_diameter_mm=0.4,
    )
    build_plain_demand(e2e_db, artifact, 6)
    assert artifact.id is not None
    return artifact.id


async def _post(api, headers, path: str, payload: dict, status: int = 201) -> dict:
    response = await api.post(path, headers=headers, json=payload)
    assert response.status_code == status, response.text
    return response.json()


async def _restore(api, headers, backup_id: str) -> None:
    await _post(api, headers, f"/api/v1/backups/{backup_id}/restore", {}, 200)


def _try_to_dispatch(session: Session) -> None:
    """Every way the queue gets looked at: a nudge, a drain and a new process."""
    wake_dispatch()
    settle()
    subprocess.run(
        [sys.executable, "-m", "tests.fakes.fleet_dispatch_process"],
        env=environment_for(session),
        check=True,
        timeout=120,
    )


async def _holds(api, headers) -> dict[int, str | None]:
    queue = await api.get("/api/v1/fleet/queue", headers=headers)
    assert queue.status_code == 200, queue.text
    return {row["id"]: row["hold_reason"] for row in queue.json()}


async def _choose_the_roll_again(api, headers, job_id: int) -> None:
    reservations = "/api/v1/spoolman/reservations/queue"
    review = await api.get(reservations, headers=headers)
    assert review.status_code == 200, review.text
    (row,) = review.json()["jobs"]
    spools = await api.get("/api/v1/spoolman/spools", headers=headers)
    assert spools.status_code == 200, spools.text
    etag = row["etag"]
    for decision in (
        {
            "action": "reselect",
            "spool_selection_target": spools.json()[0]["selection_target"],
            "spool_plan": [{"spool_id": 1, "spool_filament_id": 1}],
        },
        {"action": "release"},
    ):
        response = await api.post(
            f"{reservations}/{job_id}/decision",
            headers={**headers, "If-Match": etag},
            json=decision,
        )
        assert response.status_code == 200, response.text
        etag = response.headers["ETag"]
    assert response.json()["held"] is False


class TestRestoredQueue:
    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_prints_only_what_the_operator_releases(
        self, api, superuser_headers, e2e_db, farm, artifact_id
    ) -> None:
        batch = await _post(
            api,
            superuser_headers,
            "/api/v1/fleet/batches",
            {
                "file_id": artifact_id,
                "quantity": 2,
                "strategy": "manual",
                "printer_id": farm.printer_ids[0],
            },
        )
        routed = await _post(
            api,
            superuser_headers,
            "/api/v1/fleet/queue",
            {"file_id": artifact_id, "strategy": "least_busy"},
        )
        queued = [job["id"] for job in batch["jobs"]] + [routed["id"]]
        backup = create_backup()
        # Without a restore the queue runs: this job prints after the backup.
        settle()
        assert (0, START) in farm.commands
        for state in farm.printers:
            state.sim.cancel()
            state.sim.reset_file()
        farm.commands.clear()

        await _restore(api, superuser_headers, backup.id)
        _try_to_dispatch(e2e_db)

        assert farm.commands == []
        assert await _holds(api, superuser_headers) == dict.fromkeys(queued, RESTORED)

        released = await _post(
            api,
            superuser_headers,
            f"/api/v1/fleet/queue/{queued[1]}/operator-decision",
            {"action": "release"},
            200,
        )
        _try_to_dispatch(e2e_db)

        assert released["hold_reason"] is None
        assert farm.commands == [(0, UPLOAD), (0, START)]
        assert await _holds(api, superuser_headers) == {
            queued[0]: RESTORED,
            queued[1]: None,
            queued[2]: RESTORED,
        }

    @pytest.mark.asyncio
    async def test_keeps_the_hold_when_reserved_spools_are_reviewed(
        self, api, superuser_headers, e2e_db, farm, artifact_id
    ) -> None:
        config = e2e_db.get(SystemConfig, 1) or build_system_config(e2e_db)
        config.spoolman_base_url = farm.spoolman_url
        config.spoolman_enabled = True
        e2e_db.add(config)
        e2e_db.commit()
        spools = await api.get("/api/v1/spoolman/spools", headers=superuser_headers)
        assert spools.status_code == 200, spools.text
        job = await _post(
            api,
            superuser_headers,
            "/api/v1/fleet/queue",
            {
                "file_id": artifact_id,
                "printer_id": farm.printer_ids[1],
                "spool_id": 1,
                "spool_filament_id": 1,
                "spool_selection_target": spools.json()[0]["selection_target"],
            },
        )
        backup = create_backup()

        await _restore(api, superuser_headers, backup.id)
        # A restore already voids the spool selection; choosing the roll again
        # answers which filament to use, not whether to print.
        await _choose_the_roll_again(api, superuser_headers, job["id"])
        _try_to_dispatch(e2e_db)

        assert farm.commands == []
        assert await _holds(api, superuser_headers) == {job["id"]: RESTORED}

        await _post(
            api,
            superuser_headers,
            f"/api/v1/fleet/queue/{job['id']}/operator-decision",
            {"action": "release"},
            200,
        )
        _try_to_dispatch(e2e_db)

        assert farm.commands == [(1, UPLOAD), (1, START)]

    @pytest.mark.asyncio
    async def test_leaves_an_interrupted_upload_to_the_operator(
        self, api, superuser_headers, e2e_db, farm, artifact_id
    ) -> None:
        job = await _post(
            api,
            superuser_headers,
            "/api/v1/fleet/queue",
            {
                "file_id": artifact_id,
                "strategy": "manual",
                "printer_id": farm.printer_ids[0],
            },
        )
        uploading = e2e_db.exec(select(PrintJob).where(PrintJob.id == job["id"])).one()
        uploading.state = PrintJobState.UPLOADING
        uploading.dispatch_claimed_at = utcnow()
        e2e_db.add(uploading)
        e2e_db.commit()
        backup = create_backup()

        await _restore(api, superuser_headers, backup.id)
        _try_to_dispatch(e2e_db)
        retry = await api.post(
            f"/api/v1/fleet/queue/{job['id']}/retry", headers=superuser_headers
        )

        assert retry.status_code == 400, retry.text
        assert farm.commands == []

        resolved = await _post(
            api,
            superuser_headers,
            f"/api/v1/fleet/queue/{job['id']}/resolve-dispatch",
            {"resolution": "did_not_print"},
            200,
        )
        assert resolved["retryable"] is True
        await _post(
            api, superuser_headers, f"/api/v1/fleet/queue/{job['id']}/retry", {}, 200
        )
        _try_to_dispatch(e2e_db)

        assert farm.commands == [(0, UPLOAD), (0, START)]
