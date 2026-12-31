"""Meter jobs use the real API, catalog, engine and database with meter doubles."""

from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.time import ensure_utc, utcnow
from app.db.models import Job, JobKind, User
from app.db.models.energy import EnergyBinding, EnergyHealth, EnergyWork
from app.modules.printing.energy import (
    EnergyError,
    EnergyProvider,
    ErrorCode,
    HomeAssistantSelection,
    MeterReading,
    ReadingQuality,
    SensorSemantics,
    SourceIdentity,
    SourceUnit,
    collector,
    connections,
    sampling,
    shelly,
)
from app.modules.printing.energy import jobs as energy_jobs
from app.modules.work import service
from app.modules.work.submission import nudge_after_commit
from app.runtime.engine.inline import InlineJobEngine
from app.schemas.energy import ConnectionPatch
from tests.factories.protocols import HeadersFor, MakePrinter, MakeUser

BASE = "/api/v1/energy/connections"
SELECTION = {
    "version": 1,
    "physical_id": "bench-a",
    "energy_entity": "sensor.energy",
    "power_entity": "sensor.power",
}


@pytest.fixture
def admin(make_user: MakeUser, db_session: Session) -> User:
    user = make_user(superuser=True)
    db_session.commit()
    return user


@pytest.fixture
def probe_api(
    client: TestClient,
    headers_for: HeadersFor,
    admin: User,
    work_engine: InlineJobEngine,
) -> tuple[int, UUID]:
    headers = headers_for(admin, scope="admin")
    result = client.post(
        BASE,
        headers=headers,
        json={
            "name": "Workshop",
            "provider": "home_assistant",
            "endpoint": "https://meter.invalid",
            "token": "test-token",
        },
    )
    assert result.status_code == 201, result.text
    connection = result.json()["id"]
    result = client.post(f"{BASE}/{connection}/probe", headers=headers, json=SELECTION)
    assert result.status_code == 202, result.text
    return connection, UUID(result.json()["probe_id"])


@pytest.fixture
def home_meter(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    tokens: list[str] = []
    client_type = collector.HomeAssistantClient

    class Meter(client_type):
        async def read(self, selection: HomeAssistantSelection) -> MeterReading:
            tokens.append(self._token)
            if self._token == "expired":
                raise EnergyError(ErrorCode.AUTHENTICATION)
            power = selection.entity_id == "sensor.power"
            now = utcnow()
            return MeterReading(
                SourceIdentity(
                    EnergyProvider.HOME_ASSISTANT,
                    "device",
                    selection.entity_id,
                    SourceUnit.WATT if power else SourceUnit.WATT_HOUR,
                    SensorSemantics.INSTANTANEOUS
                    if power
                    else SensorSemantics.TOTAL_INCREASING,
                ),
                0,
                ReadingQuality.REPORTED,
                now,
                now.isoformat(),
                now,
                now,
            )

    monkeypatch.setattr(collector, "HomeAssistantClient", Meter)
    return tokens


@pytest.fixture
def bound_api(
    client: TestClient,
    headers_for: HeadersFor,
    admin: User,
    make_printer: MakePrinter,
    db_session: Session,
    work_engine: InlineJobEngine,
    probe_api: tuple[int, UUID],
    home_meter: list[str],
) -> tuple[int, int]:
    work_engine.drain()
    headers = headers_for(admin, scope="admin")
    result = client.get(
        f"{BASE}/{probe_api[0]}/sensors",
        params={"probe_id": str(probe_api[1])},
        headers=headers,
    )
    assert result.status_code == 200 and result.json()["bindable"], result.text
    printer = make_printer()
    db_session.commit()
    assert printer.id is not None
    result = client.put(
        f"/api/v1/printers/{printer.id}/energy-binding",
        json={"probe_id": str(probe_api[1]), "previous_id": None},
        headers=headers,
    )
    assert result.status_code == 200, result.text
    return printer.id, result.json()["id"]


class TestJobs:
    @pytest.mark.parametrize("timing", ["before", "during"])
    def test_probe_cannot_publish_after_admin_revocation(
        self,
        timing: str,
        probe_api: tuple[int, UUID],
        admin: User,
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[str] = []

        def revoke() -> None:
            admin.is_superuser = False
            db_session.commit()

        async def read(_client, selection) -> MeterReading:
            calls.append(selection.entity_id)
            revoke()
            now = utcnow()
            return MeterReading(
                source=SourceIdentity(
                    EnergyProvider.HOME_ASSISTANT,
                    "device",
                    selection.entity_id,
                    SourceUnit.WATT_HOUR,
                    SensorSemantics.TOTAL_INCREASING,
                ),
                value=0,
                quality=ReadingQuality.REPORTED,
                source_at=now,
                report_id=now.isoformat(),
                requested_at=now,
                received_at=now,
            )

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        if timing == "before":
            revoke()
        work_engine.drain()
        item = db_session.get(EnergyWork, probe_api[1], populate_existing=True)
        assert item is not None
        assert item.result is None
        assert item.health != EnergyHealth.CONNECTED
        assert item.lease_id is None
        assert len(calls) == (0 if timing == "before" else 1)

    def test_probe_rejects_late_evidence(
        self,
        probe_api: tuple[int, UUID],
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def read(_client, selection) -> MeterReading:
            item = db_session.get(EnergyWork, probe_api[1])
            assert item is not None
            now = utcnow()
            item.expires_at = now - timedelta(seconds=1)
            db_session.commit()
            return MeterReading(
                source=SourceIdentity(
                    EnergyProvider.HOME_ASSISTANT,
                    "device",
                    selection.entity_id,
                    SourceUnit.WATT_HOUR,
                    SensorSemantics.TOTAL_INCREASING,
                ),
                value=0,
                quality=ReadingQuality.REPORTED,
                source_at=now,
                report_id=now.isoformat(),
                requested_at=now,
                received_at=now,
            )

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        work_engine.drain()
        item = db_session.get(EnergyWork, probe_api[1], populate_existing=True)
        assert item is not None
        assert item.result is None
        assert item.due_at is None
        assert item.error_code == "energy_probe_expired"

    def test_binding_produces_a_persisted_series(
        self,
        client: TestClient,
        headers_for: HeadersFor,
        admin: User,
        work_engine: InlineJobEngine,
        bound_api: tuple[int, int],
    ) -> None:
        work_engine.drain()
        result = client.get(
            f"/api/v1/printers/{bound_api[0]}/energy",
            headers=headers_for(admin, scope="admin"),
        )
        assert result.status_code == 200, result.text
        points = result.json()["points"]
        assert {point["quantity"] for point in points} == {"energy", "power"}
        assert all(
            point["binding_id"] == bound_api[1] and point["verified_time"]
            for point in points
        )
        assert [point["value"] for point in points] == [0, 0]

    @pytest.mark.parametrize("replaced", [False, True])
    def test_shelly_binding_samples_only_the_verified_device(
        self,
        client: TestClient,
        headers_for: HeadersFor,
        admin: User,
        make_printer: MakePrinter,
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
        replaced: bool,
    ) -> None:
        device_id = "shelly-original"

        class RpcEmulator:
            async def get_json(self, path: str, *, digest_password: str | None) -> dict:
                if path == "/rpc/Shelly.GetDeviceInfo":
                    return {"id": device_id, "model": "shelly-test", "gen": 2}
                assert path == "/rpc/Switch.GetStatus?id=2"
                return {
                    "id": 2,
                    "apower": 120,
                    "aenergy": {"total": 42, "minute_ts": 0},
                }

        @asynccontextmanager
        async def open_emulator(_endpoint):
            yield RpcEmulator()

        monkeypatch.setattr(shelly, "energy_session", open_emulator)
        headers = headers_for(admin, scope="admin")
        connection = client.post(
            BASE,
            headers=headers,
            json={
                "name": "Workshop",
                "provider": "shelly",
                "endpoint": "https://meter.invalid",
            },
        )
        assert connection.status_code == 201, connection.text
        probe = client.post(
            f"{BASE}/{connection.json()['id']}/probe",
            headers=headers,
            json={"version": 1, "physical_id": "bench-a", "output": 2},
        )
        assert probe.status_code == 202, probe.text
        work_engine.drain()
        printer = make_printer()
        db_session.commit()
        if replaced:
            device_id = "shelly-replacement"
        base = f"/api/v1/printers/{printer.id}"
        bound = client.put(
            f"{base}/energy-binding",
            headers=headers,
            json={"probe_id": probe.json()["probe_id"], "previous_id": None},
        )
        assert bound.status_code == 200, bound.text
        work_engine.drain()
        result = client.get(f"{base}/energy", headers=headers)
        assert result.status_code == 200, result.text
        series = result.json()
        if replaced:
            assert series["points"] == []
            assert series["error_code"] == ErrorCode.IDENTITY_CHANGED
        else:
            assert series["health"] == EnergyHealth.CONNECTED
            assert [
                (point["quantity"], point["value"], point["verified_time"])
                for point in series["points"]
            ] == [("energy", 42_000, False), ("power", 120_000, False)]

    def test_retries_after_rotation(
        self,
        client: TestClient,
        headers_for: HeadersFor,
        admin: User,
        work_engine: InlineJobEngine,
        bound_api: tuple[int, int],
        probe_api: tuple[int, UUID],
        home_meter: list[str],
    ) -> None:
        headers = headers_for(admin, scope="admin")
        connection_url = f"{BASE}/{probe_api[0]}"
        printer_url = f"/api/v1/printers/{bound_api[0]}/energy"
        result = client.patch(
            connection_url, json={"version": 1, "token": "expired"}, headers=headers
        )
        assert result.status_code == 200, result.text
        work_engine.drain()
        result = client.get(printer_url, headers=headers)
        assert result.json()["health"] == "unauthorized"
        assert result.json()["error_code"] == "authentication"
        assert not result.json()["points"]

        result = client.patch(
            connection_url, json={"version": 2, "token": "fresh"}, headers=headers
        )
        assert result.status_code == 200, result.text
        work_engine.drain()
        series = client.get(printer_url, headers=headers).json()
        assert series["health"] == "connected"
        assert {point["binding_id"] for point in series["points"]} == {bound_api[1]}
        assert home_meter == ["test-token", "test-token", "expired", "fresh", "fresh"]

    @pytest.mark.parametrize("event", ["rotation", "cancel", "pause"])
    def test_probe_withdrawal_fences_in_flight_results(
        self,
        event: str,
        probe_api: tuple[int, UUID],
        admin: User,
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[str] = []

        async def read(_client, selection: HomeAssistantSelection) -> MeterReading:
            calls.append(selection.entity_id)
            if event == "rotation":
                connections.edit(
                    db_session,
                    admin,
                    probe_api[0],
                    ConnectionPatch(version=1, token=SecretStr("new")),
                )
            elif event == "pause":
                connections.change(db_session, admin, probe_api[0], 1, "pause")
            else:
                job = db_session.exec(
                    select(Job).where(Job.subject_key == sampling.subject(probe_api[1]))
                ).one()
                service.cancel(job.id, actor=admin)
            now = utcnow()
            return MeterReading(
                SourceIdentity(
                    EnergyProvider.HOME_ASSISTANT,
                    "device",
                    selection.entity_id,
                    SourceUnit.WATT_HOUR,
                    SensorSemantics.TOTAL_INCREASING,
                ),
                0,
                ReadingQuality.REPORTED,
                now,
                now.isoformat(),
                now,
                now,
            )

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        work_engine.drain()
        item = db_session.get(EnergyWork, probe_api[1], populate_existing=True)
        assert item is not None
        assert item.result is None
        assert item.lease_id is None
        assert item.due_at is None
        assert calls == ["sensor.energy"]

    @pytest.mark.parametrize("held", ["connection", "channel"])
    def test_connection_admission_is_bounded(
        self,
        held: str,
        bound_api: tuple[int, int],
        probe_api: tuple[int, UUID],
        home_meter: list[str],
        db_session: Session,
        work_engine: InlineJobEngine,
    ) -> None:
        now = utcnow()
        selections = (
            [
                SELECTION
                | {"energy_entity": f"sensor.other_{index}", "power_entity": None}
                for index in range(4)
            ]
            if held == "connection"
            else [SELECTION | {"power_entity": None}]
        )
        leases = [
            EnergyWork(
                connection_id=probe_api[0],
                connection_version=1,
                expires_at=now + timedelta(minutes=5),
                due_at=now + timedelta(seconds=20),
                lease_id=uuid4(),
                selection=selection,
            )
            for selection in selections
        ]
        db_session.add_all(leases)
        db_session.commit()
        home_meter.clear()
        work_engine.drain()
        assert not home_meter
        item = db_session.exec(
            select(EnergyWork).where(EnergyWork.binding_id == bound_api[1])
        ).one()
        assert item.due_at is not None and ensure_utc(item.due_at) > now

        for lease in leases:
            lease.due_at = now
        item.due_at = now
        nudge_after_commit(db_session, JobKind.PRINTING_ENERGY)
        db_session.commit()
        work_engine.drain()
        assert home_meter == ["test-token", "test-token"]

    def test_unreadable_secret_does_not_send_a_request(
        self,
        probe_api: tuple[int, UUID],
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "secrets_key", "different-test-key")
        monkeypatch.setattr(collector.HomeAssistantClient, "read", pytest.fail)
        work_engine.drain()
        item = db_session.get(EnergyWork, probe_api[1], populate_existing=True)
        assert item is not None
        assert item.health == EnergyHealth.UNAUTHORIZED
        assert item.error_code == "energy_credentials_unavailable"
        assert item.result is None

    def test_stale_preview_cannot_be_bound(
        self,
        probe_api: tuple[int, UUID],
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def read(_client, selection: HomeAssistantSelection) -> MeterReading:
            now = utcnow()
            report_time = now - timedelta(minutes=10)
            unit = (
                SourceUnit.WATT_HOUR
                if selection.entity_id == "sensor.energy"
                else SourceUnit.WATT
            )
            return MeterReading(
                SourceIdentity(
                    EnergyProvider.HOME_ASSISTANT,
                    "device",
                    selection.entity_id,
                    unit,
                    SensorSemantics.INSTANTANEOUS,
                ),
                0,
                ReadingQuality.STALE,
                report_time,
                report_time.isoformat(),
                now,
                now,
            )

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        work_engine.drain()
        item = db_session.get(EnergyWork, probe_api[1], populate_existing=True)
        assert item is not None
        result = connections.probe_result(item)
        assert result.health == EnergyHealth.DELAYED
        assert not result.bindable
        assert len(result.sensors) == 2

    def test_transient_failure_reschedules_using_retry_after(
        self,
        bound_api: tuple[int, int],
        home_meter: list[str],
        db_session: Session,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def limited(_client, _selection: HomeAssistantSelection) -> MeterReading:
            raise EnergyError(ErrorCode.RATE_LIMITED, retry_after_seconds=90)

        with monkeypatch.context() as patch:
            patch.setattr(collector.HomeAssistantClient, "read", limited)
            before = utcnow()
            work_engine.drain()
            after = utcnow()
        item = db_session.exec(
            select(EnergyWork).where(EnergyWork.binding_id == bound_api[1])
        ).one()
        assert item.error_code == "rate_limited"
        assert item.health == EnergyHealth.DELAYED
        assert item.lease_id is None and item.due_at is not None
        delay = timedelta(seconds=90)
        assert before + delay <= ensure_utc(item.due_at) <= after + delay

        # Discover the retry once its persisted deadline is due.
        item.due_at = utcnow()
        nudge_after_commit(db_session, JobKind.PRINTING_ENERGY)
        db_session.commit()
        home_meter.clear()
        work_engine.drain()
        db_session.refresh(item)
        assert item.health == EnergyHealth.CONNECTED
        assert item.failures == 0
        assert home_meter == ["test-token", "test-token"]


class _Context:
    def __init__(self, subject_key: str, *, cancelled: bool = False) -> None:
        self.job_id = str(uuid4())
        self.subject_key = subject_key
        self.attempt = 1
        self.execution_epoch = "epoch"
        self._cancelled = cancelled
        self.updates: list[dict] = []

    def cancelled(self) -> bool:
        return self._cancelled

    def update(self, **fields: object) -> None:
        self.updates.append(fields)


class TestJobHooks:
    @pytest.mark.parametrize(
        "subject",
        ["meter/00000000-0000-0000-0000-000000000000", "energy/0000000000000000"],
        ids=["prefix", "uuid-spelling"],
    )
    def test_refuses_a_foreign_subject(self, subject: str) -> None:
        with pytest.raises(ValueError):
            energy_jobs._identity(subject)

    @pytest.mark.parametrize(
        ("code", "health"),
        [
            (ErrorCode.UNAVAILABLE, EnergyHealth.NO_DATA),
            (ErrorCode.TIMEOUT, EnergyHealth.DELAYED),
            (ErrorCode.INVALID_RESPONSE, EnergyHealth.REVIEW),
        ],
    )
    def test_classifies_a_meter_failure(
        self, code: ErrorCode, health: EnergyHealth
    ) -> None:
        assert energy_jobs._problem(EnergyError(code)).health == health

    def test_ignores_hooks_for_missing_work(self, db_session: Session) -> None:
        subject = f"energy/{uuid4()}"

        energy_jobs._cancel(db_session, subject)
        energy_jobs._failed(db_session, subject, "boom")

        assert energy_jobs._retry(db_session, subject) is False

    def test_ignores_a_claim_for_another_job(self, probe_api) -> None:
        ctx = _Context(f"energy/{probe_api[1]}")

        assert energy_jobs._claim(ctx, probe_api[1]) is None

    def test_cancel_pauses_a_pending_probe(
        self, db_session: Session, probe_api
    ) -> None:
        energy_jobs._cancel(db_session, f"energy/{probe_api[1]}")

        item = db_session.get(EnergyWork, probe_api[1])
        assert item is not None
        assert (item.health, item.error_code, item.due_at) == (
            EnergyHealth.PAUSED,
            "energy_cancelled",
            None,
        )

    def test_failure_interrupts_a_pending_probe(
        self, db_session: Session, probe_api
    ) -> None:
        energy_jobs._failed(db_session, f"energy/{probe_api[1]}", "crashed")

        item = db_session.get(EnergyWork, probe_api[1])
        assert item is not None
        assert item.error_code == "energy_probe_interrupted"

    def test_retry_skips_a_probe_with_a_result(
        self, db_session: Session, work_engine: InlineJobEngine, probe_api, home_meter
    ) -> None:
        work_engine.drain()
        db_session.expire_all()

        assert energy_jobs._retry(db_session, f"energy/{probe_api[1]}") is False

    def test_retry_skips_a_probe_of_a_paused_connection(
        self, db_session: Session, admin: User, probe_api
    ) -> None:
        connections.change(db_session, admin, probe_api[0], 1, "pause")

        assert energy_jobs._retry(db_session, f"energy/{probe_api[1]}") is False

    def test_cancel_pauses_the_binding_it_samples(
        self, db_session: Session, bound_api: tuple[int, int]
    ) -> None:
        item = db_session.exec(
            select(EnergyWork).where(EnergyWork.binding_id == bound_api[1])
        ).one()

        energy_jobs._cancel(db_session, f"energy/{item.id}")

        binding = db_session.get(EnergyBinding, bound_api[1])
        assert binding is not None
        assert binding.error_code == "energy_cancelled"

    def test_compaction_stops_when_cancelled(self) -> None:
        ctx = _Context("energy-retention", cancelled=True)

        energy_jobs._compact(ctx)

        assert ctx.updates == []
