"""Printer metering through the deployed SQLite, DBOS and HTTP composition."""

from __future__ import annotations

import csv
import json
import socket
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import httpx
import pytest

from tests.e2e._energy_emulator import ENTITY, HomeAssistant
from tests.e2e._processes import vault_environment
from tests.fakes.mock_printer import create_app
from tests.fakes.server import RunningServer, start_server
from tests.paths import FIXTURES_DIR

PREFIX = "/api/v1"
USERNAME = "owner"
PASSWORD = "Password123"
TOKEN = "fixture-ha-initial-token"
REPLACEMENT_TOKEN = "fixture-ha-replacement-token"
GCODE = FIXTURES_DIR / "real_orca_ender3_benchy.gcode"


def _poll[T](
    read: Callable[[], T],
    ready: Callable[[T], bool],
    label: str,
    *,
    timeout: float = 30,
) -> T:
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if ready(value):
            return value
        assert time.monotonic() < deadline, f"{label} did not settle: {value}"
        time.sleep(0.2)


def _body(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, f"{response.request.url}: {response.text}"
    return response.json()


@pytest.fixture
def vault(tmp_path: Path) -> Iterator[httpx.Client]:
    configured = vault_environment(tmp_path, f"sqlite:///{tmp_path / 'vault.sqlite'}")
    # Retain only the harness's vault settings so developer overrides stay out.
    isolated = {
        "VAULT_DB_URL",
        "VAULT_SETUP_MODE",
        "VAULT_SECRETS_KEY",
        "VAULT_SECRETS_KEY_FILE",
        "VAULT_DATA_DIR",
        "VAULT_THUMB_DIR",
        "VAULT_STAGING_DIR",
        "VAULT_BACKUP_DIR",
        "VAULT_ARTIFACT_CACHE_ROOT",
        "VAULT_JOBS_EXECUTOR_STALE_SECONDS",
        "VAULT_JOBS_RECONCILE_INTERVAL_SECONDS",
        "VAULT_FENCE_HEARTBEAT_SECONDS",
    }
    environment = {
        key: value
        for key, value in configured.items()
        if not key.startswith("VAULT_") or key in isolated
    }
    environment |= {
        "VAULT_DATA_ROOT": str(tmp_path),
        "VAULT_SETUP_ALLOWED_HOSTS": "127.0.0.1",
        "VAULT_ENERGY_ALLOWED_NETWORKS": "127.0.0.1/32",
        "VAULT_ANALYTICS_URL": "",
        "VAULT_ANALYTICS_TELEMETRY_ENABLED": "false",
    }

    with (
        socket.socket() as listener,
        (tmp_path / "api.log").open("w+") as log,
    ):
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        fd = listener.fileno()
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.e2e._energy_emulator", str(fd)],
            cwd=tmp_path,
            env=environment,
            pass_fds=(fd,),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        listener.close()
        origin = f"http://127.0.0.1:{port}"
        with httpx.Client(
            base_url=origin, headers={"Origin": origin}, trust_env=False, timeout=10
        ) as client:
            try:

                def healthy() -> bool:
                    assert process.poll() is None, "vault process exited during startup"
                    try:
                        return client.get(
                            f"{PREFIX}/health", timeout=httpx.Timeout(5, connect=0.25)
                        ).is_success
                    except httpx.TransportError:
                        return False

                _poll(healthy, bool, "vault startup", timeout=120)
                session = _body(client.post(f"{PREFIX}/setup/session"))
                setup = _body(
                    client.post(
                        f"{PREFIX}/setup",
                        headers={"X-PrintStash-Setup-CSRF": session["csrf"]},
                        json={
                            "username": USERNAME,
                            "password": PASSWORD,
                            "storage_backend": "local",
                            "data_dir": environment["VAULT_DATA_DIR"],
                            "thumb_dir": environment["VAULT_THUMB_DIR"],
                        },
                    ),
                    201,
                )
                client.headers["Authorization"] = f"Bearer {setup['access_token']}"
                yield client
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                log.seek(0)
                print(log.read()[-16000:])


@pytest.fixture
def home_assistant() -> Iterator[tuple[HomeAssistant, RunningServer]]:
    ha = HomeAssistant(TOKEN)
    server = start_server(ha.app)
    try:
        yield ha, server
    finally:
        server.stop()


def _await_job(vault: httpx.Client, job_id: str) -> dict[str, Any]:
    return _poll(
        lambda: _body(vault.get(f"{PREFIX}/jobs/{job_id}")),
        lambda body: body["state"] in {"completed", "failed", "cancelled"},
        "background job",
    )


def _upload(vault: httpx.Client) -> tuple[int, int]:
    accepted = _body(
        vault.post(
            f"{PREFIX}/ingest/orca",
            files={"file": (GCODE.name, GCODE.read_bytes(), "text/plain")},
            data={"model_name": "Energy expenses fixture"},
        ),
        202,
    )
    job = _await_job(vault, accepted["job_id"])
    assert job["state"] == "completed", job
    return job["model_id"], job["file_id"]


def _meter(vault: httpx.Client, printer_id: int) -> dict[str, Any]:
    return _body(vault.get(f"{PREFIX}/printers/{printer_id}/energy"))


def _link(
    vault: httpx.Client, printer_id: int, endpoint: str
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    base = f"{PREFIX}/energy/connections"
    connection = _body(
        vault.post(
            base,
            json={
                "name": "Workshop outlet",
                "provider": "home_assistant",
                "allow_http": True,
                "endpoint": endpoint,
                "token": TOKEN,
            },
        ),
        201,
    )
    assert "token" not in connection
    assert "endpoint" not in connection
    url = f"{base}/{connection['id']}"
    accepted = _body(
        vault.post(
            f"{url}/probe",
            json={
                "version": connection["version"],
                "energy_entity": ENTITY,
                "physical_id": "workshop-outlet",
                "max_power_w": 3600,
            },
        ),
        202,
    )
    job = _await_job(vault, accepted["job_id"])
    assert job["state"] == "completed", job
    probe = _body(
        vault.get(f"{url}/sensors", params={"probe_id": accepted["probe_id"]})
    )
    assert probe["health"] == "connected"
    assert probe["bindable"] is True
    [sensor] = probe["sensors"]
    assert (sensor["entity_id"], sensor["value"], sensor["verified_time"]) == (
        ENTITY,
        10_000_000,
        True,
    )
    binding = _body(
        vault.put(
            f"{PREFIX}/printers/{printer_id}/energy-binding",
            json={"probe_id": probe["probe_id"], "previous_id": None},
        )
    )
    assert binding["connection_id"] == connection["id"]
    assert binding["energy_entity"] == ENTITY
    _poll(
        lambda: _meter(vault, printer_id), lambda body: body["points"], "first sample"
    )
    return url, connection, binding


def _post(
    vault: httpx.Client, url: str, key: str, payload: dict[str, Any], status: int = 200
) -> Any:
    return _body(
        vault.post(url, headers={"Idempotency-Key": key}, json=payload), status
    )


def _review_fields(review: dict[str, Any]) -> dict[str, Any]:
    return {key: review[key] for key in ("version", "preview_hash")}


def _reconcile(
    vault: httpx.Client, attempt_id: int, material: str, electricity: str = "0"
) -> dict[str, Any]:
    url = f"{PREFIX}/production-attempts/{attempt_id}"
    preview = _body(vault.get(f"{url}/cost"))
    return _post(
        vault,
        f"{url}/reconcile",
        f"reconcile-{attempt_id}",
        {
            **_review_fields(preview),
            "close": True,
            "reason": "Synthetic fixture expenses",
            "manual": {
                "currency": "EUR",
                "material": material,
                "machine": "0",
                "electricity": electricity,
            },
        },
    )


def _attempt(vault: httpx.Client, job_id: int) -> dict[str, Any]:
    [attempt] = _body(vault.get(f"{PREFIX}/print-jobs/{job_id}/attempts"))["items"]
    assert attempt["job_id"] == job_id
    assert attempt["ordinal"] == 1
    return attempt


def _log_print(
    vault: httpx.Client, model_id: int, file_id: int, *, state: str = "completed"
) -> dict[str, Any]:
    end = datetime.now(UTC)
    job = _body(
        vault.post(
            f"{PREFIX}/models/{model_id}/print-jobs",
            json={
                "file_id": file_id,
                "printer_name": "Unmetered fixture",
                "state": state,
                "started_at": (end - timedelta(minutes=1)).isoformat(),
                "finished_at": end.isoformat(),
            },
        )
    )
    return _attempt(vault, job["id"])


def _lot(
    vault: httpx.Client, attempt_id: int, produced: int, accepted: int
) -> dict[str, Any]:
    lots = f"{PREFIX}/cost-lots"
    draft = _post(
        vault,
        lots,
        f"lot-{attempt_id}",
        {
            "reference": f"Lot {attempt_id}",
            "currency": "EUR",
            "attempt_ids": [attempt_id],
        },
        201,
    )
    url = f"{lots}/{draft['id']}"
    review = _body(vault.post(f"{url}/preview"))
    _post(
        vault,
        f"{url}/confirm-output",
        f"output-{attempt_id}",
        {
            **_review_fields(review),
            "produced_units": produced,
            "accepted_units": accepted,
        },
    )
    review = _body(vault.post(f"{url}/preview"))
    return _post(vault, f"{url}/close", f"close-{attempt_id}", _review_fields(review))


def _shipment(vault: httpx.Client, lot_a: int, lot_b: int) -> dict[str, Any]:
    shipments = f"{PREFIX}/shipments"
    draft = _post(
        vault,
        shipments,
        "shipment-draft",
        {
            "currency": "EUR",
            "reference": "Three piece order",
            "items": [
                {"lot_id": lot_a, "quantity": 2},
                {"lot_id": lot_b, "quantity": 1},
            ],
            "lines": [
                {
                    "kind": "fixed",
                    "category": "packaging",
                    "label": "Box",
                    "amount": "1.00",
                },
                {
                    "kind": "fixed",
                    "category": "shipping",
                    "label": "Postage",
                    "amount": "4.01",
                },
            ],
        },
        201,
    )
    url = f"{shipments}/{draft['id']}"
    for action in ("reserve", "dispatch"):
        review = _body(vault.post(f"{url}/preview"))
        receipt = _post(vault, f"{url}/{action}", action, _review_fields(review))
    return receipt


def _report_scope() -> dict[str, str]:
    now = datetime.now(UTC)
    return {
        "currency": "EUR",
        "start": (now - timedelta(hours=1)).isoformat(),
        "end": (now + timedelta(hours=1)).isoformat(),
        "as_of": now.isoformat(),
    }


def _bundle(vault: httpx.Client, scope: dict[str, str]) -> ZipFile:
    response = vault.get(f"{PREFIX}/cost-reports/export", params=scope)
    assert response.status_code == 200, response.text
    assert response.headers["Content-Type"] == "application/zip"
    return ZipFile(BytesIO(response.content))


def _csv(archive: ZipFile, name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(archive.read(name).decode(), newline="")))


class TestPrinterEnergyExpenses:
    def test_exports_the_reconciled_metered_print(
        self, vault: httpx.Client, home_assistant: tuple[HomeAssistant, RunningServer]
    ) -> None:
        components = _body(vault.get(f"{PREFIX}/health/details"))["components"]
        assert components["database"]["backend"] == "sqlite"
        assert components["analytics"]["reason"] == "disabled"
        assert components["jobs"]["executors"] == 1

        ha, ha_server = home_assistant
        moonraker, state = create_app()
        printer_server = start_server(moonraker)
        try:
            model_id, file_id = _upload(vault)
            printer = _body(
                vault.post(
                    f"{PREFIX}/printers",
                    json={
                        "name": "Metered printer",
                        "moonraker_url": printer_server.base_url,
                    },
                ),
                201,
            )
            printer_id = printer["id"]
            connection_url, connection, binding = _link(
                vault, printer_id, ha_server.base_url
            )
            [first] = _meter(vault, printer_id)["points"]
            start = datetime.fromisoformat(first["observed_at"]).replace(tzinfo=UTC)
            _poll(
                lambda: datetime.now(UTC) - start,
                lambda elapsed: elapsed >= timedelta(seconds=1),
                "meter interval",
            )
            end = ha.publish("10.001")
            # A connection revision schedules an immediate collection. The provider
            # report and scheduled collection still travel through the real worker.
            _body(
                vault.patch(
                    connection_url,
                    json={"version": connection["version"], "name": "Printer outlet"},
                )
            )
            samples = _poll(
                lambda: _meter(vault, printer_id),
                lambda meter: any(
                    point["value"] == 10_001_000 for point in meter["points"]
                ),
                "ending sample",
            )["points"]
            assert samples[-1]["binding_id"] == first["binding_id"] == binding["id"]
            assert samples[-1]["verified_time"] is True

            # The printer's history API returns a synthetic run with the outlet
            # readings exactly at its boundaries, so no energy interpolation is owed.
            state.history.append(
                {
                    "job_id": "000001",
                    "filename": GCODE.name,
                    "status": "completed",
                    "start_time": start.timestamp(),
                    "end_time": end.timestamp(),
                    "print_duration": (end - start).total_seconds(),
                    "filament_used": 20,
                }
            )
            [imported] = _body(
                vault.post(
                    f"{PREFIX}/models/{model_id}/print-jobs/import-printer/{printer_id}"
                )
            )
            assert imported["matched_file_id"] == file_id
            [job] = _body(vault.get(f"{PREFIX}/printers/{printer_id}/jobs"))
            assert job["provider_job_id"] == "000001"
            attempt = _attempt(vault, job["id"])
        finally:
            printer_server.stop()

        assert attempt["printer_id"] == printer_id
        assert attempt["state"] == "completed"
        attempt_id = attempt["id"]
        energy = _body(vault.get(f"{PREFIX}/production-attempts/{attempt_id}/energy"))
        assert energy["source"] == "measured_counter", energy
        assert energy["energy_mwh"] == 1_000
        assert energy["counter_coverage"] == 1.0
        assert energy["estimated"] is False
        settled = _poll(
            lambda: _body(vault.get(f"{PREFIX}/production-attempts/{attempt_id}/cost")),
            lambda body: body["receipt_id"] is not None,
            "automatic cost receipt",
        )
        assert settled["state"] == "provisional"
        assert settled["energy"]["energy_mwh"] == 1_000
        receipt = _reconcile(vault, attempt_id, "3.75", "0.25")
        assert receipt["state"] == "closed"
        assert receipt["previous_id"] == settled["receipt_id"]
        assert Decimal(receipt["total"]) == Decimal("4.00")
        assert receipt["energy"]["energy_mwh"] == 1_000
        assert receipt["energy"]["counter_coverage"] == 1.0

        other = _log_print(vault, model_id, file_id)
        _reconcile(vault, other["id"], "3")
        lot_a = _lot(vault, attempt_id, produced=2, accepted=2)
        lot_b = _lot(vault, other["id"], produced=1, accepted=1)
        assert Decimal(lot_a["receipt"]["cost_per_unit"]) == Decimal("2")
        assert Decimal(lot_b["receipt"]["cost_per_unit"]) == Decimal("3")
        shipment = _shipment(vault, lot_a["id"], lot_b["id"])
        assert shipment["state"] == "dispatched"
        assert shipment["receipt"]["allocation"]["total_minor_units"] == "1201"

        scope = _report_scope()
        report_url = f"{PREFIX}/cost-reports"
        before = _body(vault.get(report_url, params=scope))
        with httpx.Client(
            base_url=vault.base_url, trust_env=False, timeout=10
        ) as fresh:
            login = _body(
                fresh.post(
                    f"{PREFIX}/auth/login",
                    json={"username": USERNAME, "password": PASSWORD},
                )
            )
            fresh.headers["Authorization"] = f"Bearer {login['access_token']}"
            assert (
                _body(fresh.get(f"{PREFIX}/production-attempts/{attempt_id}/cost"))
                == receipt
            )
            # The dispatched shipment took both accepted pieces.
            assert _body(fresh.get(f"{PREFIX}/cost-lots/{lot_a['id']}")) == {
                **lot_a,
                "available_units": 0,
            }
            assert _body(fresh.get(f"{PREFIX}/shipments/{shipment['id']}")) == shipment
            assert _body(fresh.get(report_url, params=scope)) == before
            with _bundle(fresh, scope) as archive:
                rows = {
                    int(row["attempt_id"]): row for row in _csv(archive, "attempts.csv")
                }
                metered = rows[attempt_id]
                assert metered["historical_job_id"] == str(job["id"])
                assert metered["receipt_id"] == str(receipt["receipt_id"])
                assert metered["energy_source"] == "measured_counter"
                assert Decimal(metered["energy_kwh"]) == Decimal("0.001")
                assert (
                    Decimal(metered["counter_seconds"])
                    == Decimal(metered["possible_seconds"])
                    > 0
                )
                assert Decimal(metered["complete_cost"]) == Decimal("4.00")

                readings = _csv(archive, "readings.csv")
                assert [int(row["value"]) for row in readings] == [
                    10_000_000,
                    10_001_000,
                ]
                assert {row["binding_id"] for row in readings} == {str(binding["id"])}
                assert {row["source"] for row in readings} == {"home_assistant"}
                assert {row["verified_time"] for row in readings} == {"true"}

                positions: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
                for row in _csv(archive, "positions.csv"):
                    assert row["shipment_id"] == str(shipment["id"])
                    for position in range(int(row["start"]), int(row["end"])):
                        positions[int(row["lot_id"]), position] += Decimal(
                            row["minor_units_per_position"]
                        ).scaleb(-2)
                assert positions == {
                    (lot_a["id"], 1): Decimal("3.68"),
                    (lot_a["id"], 2): Decimal("3.67"),
                    (lot_b["id"], 1): Decimal("4.66"),
                }
                manifest = json.loads(archive.read("manifest.json"))
                assert manifest["totals"] == before["totals"]
        assert Decimal(before["totals"]["delivered"]["posted_cost"]) == Decimal("12.01")

    def test_resumes_the_binding_after_token_rotation(
        self, vault: httpx.Client, home_assistant: tuple[HomeAssistant, RunningServer]
    ) -> None:
        ha, server = home_assistant
        printer_app, _ = create_app()
        printer = start_server(printer_app)
        try:
            printer_id = _body(
                vault.post(
                    f"{PREFIX}/printers",
                    json={
                        "name": "Rotation fixture",
                        "moonraker_url": printer.base_url,
                    },
                ),
                201,
            )["id"]
            url, connection, binding = _link(vault, printer_id, server.base_url)
            ha.rotate(REPLACEMENT_TOKEN)
            edited = _body(
                vault.patch(
                    url,
                    json={"version": connection["version"], "name": "Revoked token"},
                )
            )
            failed = _poll(
                lambda: _body(vault.get(url)),
                lambda body: body["health"] == "unauthorized",
                "revoked credentials",
            )
            assert 401 in ha.statuses
            assert failed["error_code"] == "authentication"
            ha.publish("10.000001")
            rotated = _body(
                vault.patch(
                    url, json={"version": edited["version"], "token": REPLACEMENT_TOKEN}
                )
            )
            recovered = _poll(
                lambda: _meter(vault, printer_id),
                lambda meter: (
                    meter["health"] == "connected" and len(meter["points"]) == 2
                ),
                "credential rotation",
            )
            assert ha.statuses[-1] == 200
            assert {point["binding_id"] for point in recovered["points"]} == {
                binding["id"]
            }
            assert [point["value"] for point in recovered["points"]] == [
                10_000_000,
                10_000_001,
            ]
            for read in (failed, rotated, recovered, _body(vault.get(url))):
                public = json.dumps(read)
                assert TOKEN not in public
                assert REPLACEMENT_TOKEN not in public
                assert server.base_url not in public
        finally:
            printer.stop()

    def test_closes_rejected_output_as_a_loss(self, vault: httpx.Client) -> None:
        model_id, file_id = _upload(vault)
        attempt = _log_print(vault, model_id, file_id, state="failed")
        _reconcile(vault, attempt["id"], "2")
        lot = _lot(vault, attempt["id"], produced=1, accepted=0)
        receipt = lot["receipt"]
        assert receipt["loss"] is True
        assert Decimal(receipt["total"]) == Decimal("2")
        assert receipt["cost_per_unit"] is None
        assert receipt["positions"] == []
        availability = _body(
            vault.get(f"{PREFIX}/shipments/availability", params={"lot_id": lot["id"]})
        )
        assert availability["accepted"] == availability["free"] == 0

    def test_exports_zero_cost_distinct_from_unknown(self, vault: httpx.Client) -> None:
        model_id, file_id = _upload(vault)
        zero = _log_print(vault, model_id, file_id)["id"]
        unknown = _log_print(vault, model_id, file_id)["id"]
        _reconcile(vault, zero, "0")

        scope = _report_scope()
        report = _body(vault.get(f"{PREFIX}/cost-reports", params=scope))
        by_attempt = {row["attempt_id"]: row for row in report["attempts"]}
        assert Decimal(by_attempt[zero]["complete_cost"]) == Decimal(0)
        assert by_attempt[unknown]["complete_cost"] is None
        with _bundle(vault, scope) as archive:
            rows = {
                int(row["attempt_id"]): row for row in _csv(archive, "attempts.csv")
            }
            assert Decimal(rows[zero]["complete_cost"]) == Decimal(0)
            assert rows[unknown]["complete_cost"] == ""
