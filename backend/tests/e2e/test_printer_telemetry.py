"""Provider readings reach fleet estimates and the persisted telemetry history."""

from datetime import UTC, datetime, timedelta

import pycentauri.client as pycentauri_client
import pytest
from printstash_core_testkit import (
    mock_creality,
    mock_duet,
    mock_flashforge,
    mock_raise3d,
    mock_ultimaker,
)
from printstash_core_testkit.mock_printer import ChamberSource
from pydantic import SecretStr
from sqlmodel import Session
from starlette.applications import Starlette

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import Printer, PrinterProvider
from app.modules.analytics import telemetry_jobs
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    build_provider_registry,
    status_from_reply,
)
from tests.factories import build_printer
from tests.fakes import mock_octoprint, mock_printer, mock_prusalink
from tests.fakes.mock_centauri import start_cc1_server
from tests.fakes.print_sim import PrintSim
from tests.fakes.server import RunningServer, start_server

_START = datetime(2026, 3, 1, tzinfo=UTC)
_INTERVAL = TelemetryInterval.SECONDS_30
_END = _START + timedelta(seconds=_INTERVAL.seconds)


@pytest.fixture
def telemetry_path(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
    monkeypatch.setitem(_overlay, "analytics_telemetry_interval", _INTERVAL)
    monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: _START)
    return tmp_path / "analytics.duckdb"


@pytest.fixture
def carbon_counters():
    return {"TotalTicks": 61, "CurrentLayer": 4, "TotalLayer": 50, "PrintSpeedPct": 130}


@pytest.fixture
def printing_device(request, e2e_db, monkeypatch, carbon_counters):
    provider = request.param
    if provider is PrinterProvider.ELEGOO_CENTAURI:
        sim = PrintSim(total_mm=1000, total_seconds=61, print_seconds=61)
        server = start_cc1_server(sim, print_counters=carbon_counters)
        request.addfinalizer(server.stop)
        monkeypatch.setattr(pycentauri_client, "WS_PORT", server.port)
        printer = build_printer(
            e2e_db, provider=provider, elegoo_centauri_host="127.0.0.1"
        )
    elif provider is PrinterProvider.PRUSALINK:
        app, sim = mock_prusalink.create_app(total_seconds=61, api_key="test-key")
        server = start_server(app)
        request.addfinalizer(server.stop)
        printer = build_printer(
            e2e_db,
            provider=provider,
            prusalink_url=server.base_url,
            prusalink_auth_mode="api_key",
            prusalink_api_key="test-key",
        )
    elif provider is PrinterProvider.OCTOPRINT:
        app, sim = mock_octoprint.create_app(total_seconds=61, api_key="test-key")
        server = start_server(app)
        request.addfinalizer(server.stop)
        printer = build_printer(
            e2e_db,
            provider=provider,
            octoprint_url=server.base_url,
            octoprint_api_key="test-key",
        )
    else:
        raise ValueError(provider)
    sim.speed = 0
    sim.start("demo.gcode")
    return printer


@pytest.fixture
def native_printer(request: pytest.FixtureRequest, e2e_db: Session) -> Printer:
    def serve(app: Starlette) -> RunningServer:
        server = start_server(app)
        request.addfinalizer(server.stop)
        return server

    provider = request.param
    if provider is PrinterProvider.CREALITY_LAN:
        server = serve(mock_creality.printing_device())
        return build_printer(
            e2e_db, provider=provider, creality_url=f"ws://127.0.0.1:{server.port}"
        )
    if provider is PrinterProvider.DUET:
        return build_printer(
            e2e_db,
            provider=provider,
            duet_url=serve(mock_duet.printing_device()).base_url,
        )
    if provider is PrinterProvider.ULTIMAKER:
        return build_printer(
            e2e_db,
            provider=provider,
            ultimaker_url=serve(mock_ultimaker.printing_device()).base_url,
        )
    if provider is PrinterProvider.RAISE3D:
        app, pro2 = mock_raise3d.create_app()
        return build_printer(
            e2e_db,
            provider=provider,
            raise3d_url=serve(app).base_url,
            raise3d_password=pro2.password,
        )
    if provider is PrinterProvider.FLASHFORGE:
        app, device = mock_flashforge.create_app("ad5x")
        return build_printer(
            e2e_db,
            provider=provider,
            flashforge_url=serve(app).base_url,
            flashforge_serial=device.serial,
            flashforge_check_code=device.check_code,
        )
    raise ValueError(provider)


async def _sample(printer, path, at=_START):
    samples = await telemetry_jobs.sample_printers(
        [printer],
        {},
        at,
        build_provider_registry(),
        expires_at=at + timedelta(seconds=_INTERVAL.seconds),
    )
    append_duckdb(path, samples, None, interval=_INTERVAL, at=at)


async def _poll(hub, printer):
    client = build_provider_registry()(printer)
    status = status_from_reply(await client.query_status())
    assert status is not None
    await hub._handle_status(
        printer.id, status, client=client, provider=printer.provider
    )


class TestPrinterTelemetry:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("name", "percent"), [("fan", 50), ("speed", 125)])
    async def test_reports_native_percentages(
        self, api, superuser_headers, e2e_db, telemetry_path, name, percent
    ):
        server = start_server(mock_duet.printing_device())
        try:
            printer = build_printer(
                e2e_db, provider=PrinterProvider.DUET, duet_url=server.base_url
            )
            await _sample(printer, telemetry_path)
        finally:
            server.stop()

        response = await api.get(
            "/api/v1/analytics/series",
            params={
                "printer_id": printer.id,
                "series": name,
                "from": _START.isoformat(),
                "to": (_END + timedelta(seconds=_INTERVAL.seconds)).isoformat(),
            },
            headers=superuser_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["series"][name] == {
            "kind": "last",
            "unit": "percent",
            "last": [percent, None],
            "n": [1, 0],
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("profile", "variant", "tool", "heater", "nozzle", "chamber"),
        [
            ("snapmaker_u1", "snapmaker_u1", "extruder2", None, 220, 34),
            ("snapmaker_u1", "snapmaker_u1", "extruder3", None, 205, 34),
            ("sovol_sv08", "sovol_sv08", "extruder", None, 215, None),
            (
                "sovol_sv08_max",
                "sovol_sv08",
                "extruder",
                "heater_generic chamber_temp",
                215,
                36,
            ),
            (
                "sovol_zero",
                "sovol_zero",
                "extruder",
                "heater_generic chamber_heater",
                215,
                36,
            ),
            ("creality_k2", "creality_k2", "extruder", None, 215, 33),
            ("sovol_sv06_ace", "sovol_sv06_ace", "extruder", None, 215, None),
            ("sovol_sv06_plus_ace", "sovol_sv06_ace", "extruder", None, 215, None),
        ],
    )
    async def test_records_variant_sensors(
        self,
        api,
        e2e_db,
        telemetry_path,
        profile,
        variant,
        tool,
        heater: ChamberSource | None,
        nozzle,
        chamber: float | None,
    ):
        app, state = mock_printer.create_app(profile=profile)
        state.active_extruder = tool
        if heater is not None:
            assert chamber is not None
            state.chamber_temperatures[heater] = chamber
        server = start_server(app)
        try:
            printer = build_printer(
                e2e_db, provider_variant=variant, moonraker_url=server.base_url
            )
            await _sample(printer, telemetry_path)
        finally:
            server.stop()
        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT nozzle_c, nozzle_target_c, bed_c, chamber_c, fan "
                "FROM printer_telemetry WHERE printer_id = ?",
                [printer.id],
            ).fetchall()
        assert len(rows) == 1
        assert rows[0][:4] == (nozzle, nozzle, 25, chamber)
        assert rows[0][4] == pytest.approx(0.4 if tool == "extruder3" else 0.6)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "printing_device", [PrinterProvider.ELEGOO_CENTAURI], indirect=True
    )
    async def test_records_carbon_measurements(
        self, api, telemetry_path, printing_device
    ):
        await _sample(printing_device, telemetry_path)

        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT chamber_c, fan, speed FROM printer_telemetry WHERE printer_id = ?",
                [printing_device.id],
            ).fetchall()
        assert rows == [(32.0, pytest.approx(0.58), pytest.approx(1.3))]

    @pytest.mark.asyncio
    async def test_records_a_creator_tool_change(
        self, api, e2e_db, telemetry_path, monkeypatch
    ):
        app, device = mock_flashforge.create_app("creator5-pro")
        server = start_server(app)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.FLASHFORGE,
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            )
            await _sample(printer, telemetry_path)
            assert device.advance()
            monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: _END)
            await _sample(printer, telemetry_path, at=_END)
        finally:
            server.stop()
        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT nozzle_c, nozzle_target_c, bed_c, chamber_c, fan, speed "
                "FROM printer_telemetry WHERE printer_id = ? ORDER BY sampled_at",
                [printer.id],
            ).fetchall()
        assert rows == [(215, 215, 30, 22, 0, 1), (209, 210, 35, 26, 1, 1)]

    @pytest.mark.asyncio
    async def test_records_flashforge_measurements(self, api, e2e_db, telemetry_path):
        app, device = mock_flashforge.create_app()
        server = start_server(app)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.FLASHFORGE,
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            )
            await _sample(printer, telemetry_path)
        finally:
            server.stop()
        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT nozzle_c, bed_c, progress, fan, chamber_c, speed FROM printer_telemetry WHERE printer_id = ?",
                [printer.id],
            ).fetchall()
        assert rows == [(218.5, 59.5, 0.25, 0.5, None, None)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("source", "reading"),
        [
            ("octoprint", 32.5),
            ("octoprint", 0),
            ("octoprint", None),
            ("temperature_sensor chamber", 31.5),
            ("heater_generic chamber", 0),
            ("heater_generic chamber", None),
        ],
    )
    async def test_records_optional_chamber_readings(
        self, api, superuser_headers, e2e_db, telemetry_path, source, reading
    ):
        if source == "octoprint":
            pair = (reading, 40) if reading is not None else None
            app, _ = mock_octoprint.create_app(chamber=pair)
            provider = PrinterProvider.OCTOPRINT
        else:
            app, state = mock_printer.create_app()
            if reading is not None:
                state.chamber_temperatures[source] = reading
            provider = PrinterProvider.MOONRAKER
        server = start_server(app)
        try:
            if provider is PrinterProvider.OCTOPRINT:
                printer = build_printer(
                    e2e_db, provider=provider, octoprint_url=server.base_url
                )
            else:
                printer = build_printer(
                    e2e_db, provider=provider, moonraker_url=server.base_url
                )
            await _sample(printer, telemetry_path)
        finally:
            server.stop()

        response = await api.get(
            "/api/v1/analytics/series",
            params={
                "printer_id": printer.id,
                "series": "nozzle,chamber",
                "from": _START.isoformat(),
                "to": _END.isoformat(),
            },
            headers=superuser_headers,
        )
        assert response.status_code == 200, response.text
        series = response.json()["series"]
        assert series["nozzle"]["n"] == [1]
        assert series["chamber"]["avg"] == [reading]
        assert series["chamber"]["n"] == [int(reading is not None)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "printing_device",
        [
            PrinterProvider.OCTOPRINT,
            PrinterProvider.PRUSALINK,
            PrinterProvider.ELEGOO_CENTAURI,
        ],
        indirect=True,
    )
    async def test_shows_the_printer_countdown_in_the_fleet(
        self, api, superuser_headers, printing_device
    ):
        await _poll(PrinterHub(), printing_device)

        summary = await api.get("/api/v1/fleet/summary", headers=superuser_headers)
        assert summary.status_code == 200, summary.text
        (printer,) = summary.json()["printers"]
        assert printer["current_job_name"] == "demo.gcode"
        assert printer["remaining_minutes"] == 2

        overview = await api.get("/api/v1/fleet/overview", headers=superuser_headers)
        assert overview.status_code == 200, overview.text
        (running,) = overview.json()["running"]
        observed = datetime.fromisoformat(running["observed_at"])
        finish = datetime.fromisoformat(running["estimated_finish_at"])
        assert finish - observed == timedelta(minutes=2)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "printing_device", [PrinterProvider.ELEGOO_CENTAURI], indirect=True
    )
    async def test_forgets_a_withdrawn_centauri_estimate(
        self, api, superuser_headers, printing_device, carbon_counters
    ):
        hub = PrinterHub()
        await _poll(hub, printing_device)
        before = await api.get("/api/v1/fleet/summary", headers=superuser_headers)
        assert before.json()["printers"][0]["remaining_minutes"] == 2

        del carbon_counters["TotalTicks"]
        await _poll(hub, printing_device)

        summary = await api.get("/api/v1/fleet/summary", headers=superuser_headers)
        assert summary.json()["printers"][0]["remaining_minutes"] is None
        overview = await api.get("/api/v1/fleet/overview", headers=superuser_headers)
        assert overview.json()["running"][0]["estimated_finish_at"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "printing_device", [PrinterProvider.ELEGOO_CENTAURI], indirect=True
    )
    async def test_preserves_centauri_layer_evidence(
        self, api, superuser_headers, printing_device, carbon_counters
    ):
        hub = PrinterHub()
        await _poll(hub, printing_device)
        carbon_counters.clear()
        await _poll(hub, printing_device)

        queue = await api.get("/api/v1/fleet/queue", headers=superuser_headers)
        assert queue.status_code == 200, queue.text
        (job,) = queue.json()
        assert job["printer_id"] == printing_device.id
        assert job["external_current_layer"] == 4
        assert job["external_total_layers"] == 50
        assert job["reproducibility"]["level"] == "basic"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "printing_device", [PrinterProvider.PRUSALINK], indirect=True
    )
    async def test_records_the_prusalink_speed_factor(
        self, api, telemetry_path, printing_device
    ):
        await _sample(printing_device, telemetry_path)

        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT speed FROM printer_telemetry WHERE printer_id = ?",
                [printing_device.id],
            ).fetchall()
        assert rows == [(1.0,)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("native_printer", "expected"),
        [
            (PrinterProvider.CREALITY_LAN, (255.02, 99.37, 0.99, 0.15, 34, 1)),
            (PrinterProvider.RAISE3D, (276, 99, 0.011019070148468018, 0.5, None, 1)),
            (
                PrinterProvider.ULTIMAKER,
                (22.8, 44.4, 0.25226004420178255, None, None, None),
            ),
            (PrinterProvider.DUET, (218.5, 59.5, 0.25, 0.5, None, 1.25)),
            (PrinterProvider.FLASHFORGE, (218.62, 54.8, 0.611906, 0, None, 1)),
        ],
        indirect=["native_printer"],
    )
    async def test_records_native_measurements(
        self, api, telemetry_path, native_printer: Printer, expected
    ) -> None:
        await _sample(native_printer, telemetry_path)

        with connect(telemetry_path) as ledger:
            rows = ledger.execute(
                "SELECT nozzle_c, bed_c, progress, fan, chamber_c, speed FROM printer_telemetry WHERE printer_id = ?",
                [native_printer.id],
            ).fetchall()
        assert rows == [pytest.approx(expected)]
