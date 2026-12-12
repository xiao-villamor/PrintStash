"""Evaluate alerts against deterministic, persisted metering facts."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session

from app.db.models.energy import EnergyBinding, EnergyConnection, EnergyHealth
from app.db.models.energy_alerts import EnergyIdleInterval
from app.db.models.energy_tariffs import EnergyTariff, TariffKind
from app.modules.printing.energy import alerts
from app.schemas.energy_alerts import RuleWrite
from tests.factories.energy_meters import Meter
from tests.factories.energy_meters import meter as meter
from tests.factories.protocols import MakePrinter, MakeUser

START = datetime(2026, 1, 15, 12)
MINUTE = timedelta(minutes=1)
WINDOW = 5 * MINUTE
END = START + WINDOW


@pytest.fixture
def bound(db_session: Session, meter: Meter) -> EnergyBinding:
    binding = db_session.get_one(
        EnergyBinding, meter.bind(start=START - timedelta(days=1))
    )
    connection = db_session.get_one(EnergyConnection, binding.connection_id)
    connection.health = EnergyHealth.CONNECTED
    connection.created_at = connection.updated_at = binding.started_at
    db_session.commit()
    return binding


@pytest.fixture
def set_rule(db_session: Session, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch):
    actor = make_user(superuser=True)
    monkeypatch.setattr(alerts, "utcnow", lambda: START)

    def set_rule(
        printer_id: int, kind: str, previous_version: int | None = None, **settings
    ):
        return alerts.configure(
            db_session,
            actor,
            printer_id,
            RuleWrite.model_validate(
                {
                    "previous_version": previous_version,
                    "settings": {"kind": kind, "enabled": True, "window_minutes": 5}
                    | settings,
                }
            ),
        )

    return set_rule


def _reading_window(
    meter: Meter,
    binding: EnergyBinding,
    start: datetime = START,
    *,
    wh_per_minute: int = 2,
    minutes: int = 5,
    first_mwh: int = 0,
    verified: bool = True,
) -> None:
    assert binding.id is not None
    for minute in range(minutes + 1):
        meter.reading(
            binding.id,
            start + minute * MINUTE,
            first_mwh + minute * wh_per_minute * 1_000,
            verified=verified,
        )


def _idle(session: Session, meter: Meter, start: datetime = START, end: datetime = END):
    session.add(
        EnergyIdleInterval(printer_id=meter.printer_id, started_at=start, ended_at=end)
    )
    session.flush()


def _tariff(
    session: Session,
    meter: Meter,
    currency: str = "EUR",
    *,
    at: datetime = START,
    version: int = 1,
    bands: list[dict] | None = None,
) -> None:
    day = [{"start_minute": 0, "end_minute": 1440, "rate_per_kwh": "0.5"}]
    session.add(
        EnergyTariff(
            printer_id=meter.printer_id,
            version=version,
            effective_at=at,
            recorded_at=START,
            created_by=None,
            kind=TariffKind.CALENDAR,
            calendar={
                "currency": currency,
                "zone": "UTC",
                "weekdays": [bands or day] * 7,
            },
        )
    )
    session.flush()


class TestAlerts:
    def test_credential_episode(
        self,
        db_session: Session,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
    ) -> None:
        set_rule(meter.printer_id, "credential")
        connection = db_session.get_one(EnergyConnection, bound.connection_id)
        connection.health, connection.error_code = (
            EnergyHealth.UNAUTHORIZED,
            "authentication",
        )
        db_session.flush()
        assert alerts.evaluate(db_session, now=START)["unknown"] == 1
        assert alerts.evaluate(db_session, now=END - MINUTE)["opened"] == 0
        assert alerts.evaluate(db_session, now=END)["opened"] == 1
        assert alerts.evaluate(db_session, now=END + MINUTE)["opened"] == 0
        # Mere rotation or an unrelated authorization error is not proof of recovery.
        connection.health, connection.error_code = (
            EnergyHealth.UNAUTHORIZED,
            "energy_admin_required",
        )
        db_session.flush()
        assert alerts.evaluate(db_session, now=END + 2 * MINUTE)["unknown"] == 1
        connection.health, connection.error_code = EnergyHealth.CONNECTED, None
        connection.last_success = END + 3 * MINUTE
        db_session.flush()
        assert alerts.evaluate(db_session, now=END + 3 * MINUTE)["recovered"] == 1
        connection.health, connection.error_code = (
            EnergyHealth.UNAUTHORIZED,
            "invalid_credential",
        )
        db_session.flush()
        alerts.evaluate(db_session, now=END + 4 * MINUTE)
        assert alerts.evaluate(db_session, now=END + 9 * MINUTE)["opened"] == 1
        assert [
            episode.recovered_at is None
            for episode in alerts.read(db_session, meter.printer_id).episodes
        ] == [
            True,
            False,
        ]

    def test_missing_data(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(meter.printer_id, "missing_data")
        assert alerts.evaluate(db_session, now=END - MINUTE)["unknown"] == 1
        assert alerts.evaluate(db_session, now=END.replace(tzinfo=UTC))["opened"] == 1
        assert alerts.evaluate(db_session, now=END + MINUTE)["opened"] == 0
        bound.last_success = END + MINUTE
        db_session.flush()
        assert alerts.evaluate(db_session, now=END + 2 * MINUTE)["recovered"] == 1

    @pytest.mark.parametrize(
        "reason", ["unbound", "paused", "review", "stale_binding", "clock", "recent"]
    )
    def test_ignored_meter_state(
        self,
        db_session: Session,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
        reason: str,
    ) -> None:
        set_rule(meter.printer_id, "missing_data")
        match reason:
            case "unbound":
                bound.ended_at = START
            case "paused":
                bound.health = EnergyHealth.PAUSED
            case "review":
                bound.health = EnergyHealth.REVIEW
            case "stale_binding":
                bound.connection_version += 1
            case "clock":
                bound.last_success = END + MINUTE
            case "recent":
                bound.last_success = START
        db_session.flush()
        assert alerts.evaluate(db_session, now=END)["opened"] == 0

    def test_idle_evidence(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(meter.printer_id, "high_idle", threshold=100, min_coverage_percent=80)
        _reading_window(meter, bound)
        _idle(db_session, meter, end=END + WINDOW)
        assert alerts.evaluate(db_session, now=END)["unknown"] == 1
        # A claim about a finished interval can be considered on the next pass.
        _idle(db_session, meter)
        assert alerts.evaluate(db_session, now=END + MINUTE)["opened"] == 1
        _reading_window(meter, bound, END + MINUTE, wh_per_minute=0, first_mwh=10_000)
        assert alerts.evaluate(db_session, now=END + MINUTE + WINDOW)["recovered"] == 1

    @pytest.mark.parametrize(
        "uncertainty", ["no_idle", "coverage", "print", "unverified", "quantization"]
    )
    def test_idle_uncertainty(
        self,
        db_session: Session,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
        uncertainty: str,
    ) -> None:
        set_rule(meter.printer_id, "high_idle", threshold=120, min_coverage_percent=80)
        if uncertainty != "no_idle":
            _idle(db_session, meter)
        if uncertainty == "print":
            meter.attempt((START + MINUTE, END - MINUTE))
        _reading_window(
            meter,
            bound,
            wh_per_minute=2 if uncertainty == "quantization" else 3,
            minutes=3 if uncertainty == "coverage" else 5,
            verified=uncertainty != "unverified",
        )
        assert alerts.evaluate(db_session, now=END) == {
            "evaluated": 1,
            "opened": 0,
            "recovered": 0,
            "unknown": 1,
        }

    def test_cost_reference(
        self,
        db_session: Session,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        set_rule(
            meter.printer_id,
            "cost_deviation",
            threshold=30,
            min_coverage_percent=60,
            references=[
                {"currency": "USD", "amount_per_hour": "0.06"},
                {"currency": "EUR", "amount_per_hour": "0.01"},
            ],
        )
        _tariff(db_session, meter)
        _reading_window(meter, bound)
        assert alerts.evaluate(db_session, now=END)["opened"] == 1
        # The measured EUR 0.06/h matches the new base. It can only close the
        # current episode once the entire comparison window uses that base.
        monkeypatch.setattr(alerts, "utcnow", lambda: END + MINUTE)
        set_rule(
            meter.printer_id,
            "cost_deviation",
            1,
            threshold=30,
            min_coverage_percent=60,
            references=[{"currency": "EUR", "amount_per_hour": "0.06"}],
        )
        _reading_window(meter, bound, END + MINUTE, first_mwh=12_000)
        assert alerts.evaluate(db_session, now=END + MINUTE)["unknown"] == 1
        assert (
            alerts.read(db_session, meter.printer_id).episodes[0].recovered_at is None
        )
        assert alerts.evaluate(db_session, now=END + MINUTE + WINDOW)["recovered"] == 1

    @pytest.mark.parametrize(
        "uncertainty",
        ["currency", "tariff", "revision", "coverage", "reference", "band"],
    )
    def test_cost_uncertainty(
        self,
        db_session: Session,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
        monkeypatch: pytest.MonkeyPatch,
        uncertainty: str,
    ) -> None:
        if uncertainty == "reference":
            monkeypatch.setattr(alerts, "utcnow", lambda: START + MINUTE)
        set_rule(
            meter.printer_id,
            "cost_deviation",
            threshold=25,
            min_coverage_percent=80,
            references=[{"currency": "EUR", "amount_per_hour": "0.06"}],
        )
        if uncertainty != "tariff":
            bands = (
                [
                    {"start_minute": 0, "end_minute": 722, "rate_per_kwh": "0.1"},
                    {"start_minute": 722, "end_minute": 1440, "rate_per_kwh": "0.8"},
                ]
                if uncertainty == "band"
                else None
            )
            _tariff(
                db_session,
                meter,
                "JPY" if uncertainty == "currency" else "EUR",
                bands=bands,
            )
        if uncertainty == "revision":
            _tariff(db_session, meter, at=START + MINUTE, version=2)
        if uncertainty == "band":
            assert bound.id is not None
            # A two-minute pair across the band change could fall on either side of the threshold.
            for minute in (0, 1, 3, 4, 5):
                meter.reading(bound.id, START + minute * MINUTE, minute * 2_000)
        else:
            _reading_window(
                meter,
                bound,
                wh_per_minute=3,
                minutes=3 if uncertainty == "coverage" else 5,
            )
        assert alerts.evaluate(db_session, now=END)["unknown"] == 1
        assert alerts.read(db_session, meter.printer_id).episodes == []

    def test_bounded_pass(
        self,
        db_session: Session,
        make_printer: MakePrinter,
        meter: Meter,
        bound: EnergyBinding,
        set_rule,
    ) -> None:
        set_rule(meter.printer_id, "missing_data")
        for _ in range(2):
            printer_id = make_printer().id
            assert printer_id is not None
            set_rule(printer_id, "missing_data")
        assert alerts.evaluate(db_session, now=END, limit=0)["evaluated"] == 0
        assert alerts.evaluate(db_session, now=END, limit=2)["evaluated"] == 2
        assert alerts.evaluate(db_session, now=END, limit=2)["evaluated"] == 1
        assert alerts.evaluate(db_session, now=END, limit=2)["evaluated"] == 0

    def test_evaluation_can_roll_back(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(meter.printer_id, "missing_data")
        assert alerts.evaluate(db_session, now=END)["opened"] == 1
        db_session.rollback()
        assert alerts.read(db_session, meter.printer_id).episodes == []
        assert alerts.evaluate(db_session, now=END)["opened"] == 1

    def test_disable_suspends_existing_episode(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(meter.printer_id, "missing_data")
        assert alerts.evaluate(db_session, now=END)["opened"] == 1
        set_rule(meter.printer_id, "missing_data", 1, enabled=False)
        assert alerts.read(db_session, meter.printer_id).episodes == []
        assert alerts.evaluate(db_session, now=END + MINUTE)["evaluated"] == 0
        set_rule(meter.printer_id, "missing_data", 2)
        assert alerts.evaluate(db_session, now=END + WINDOW)["opened"] == 0
        assert len(alerts.read(db_session, meter.printer_id).episodes) == 1

    def test_missing_idle_coverage_does_not_close_episode(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(meter.printer_id, "high_idle", threshold=100, min_coverage_percent=80)
        _reading_window(meter, bound)
        _idle(db_session, meter)
        assert alerts.evaluate(db_session, now=END)["opened"] == 1
        assert alerts.evaluate(db_session, now=END + WINDOW)["unknown"] == 1
        assert (
            alerts.read(db_session, meter.printer_id).episodes[0].recovered_at is None
        )

    def test_cost_compares_covered_duration(
        self, db_session: Session, meter: Meter, bound: EnergyBinding, set_rule
    ) -> None:
        set_rule(
            meter.printer_id,
            "cost_deviation",
            threshold=25,
            min_coverage_percent=60,
            references=[{"currency": "EUR", "amount_per_hour": "0.06"}],
        )
        _tariff(db_session, meter)
        _reading_window(meter, bound, minutes=3)
        # The expected expense is for the three observed minutes. Comparing the
        # observed expense to the entire window would create a spurious shortfall.
        assert alerts.evaluate(db_session, now=END) == {
            "evaluated": 1,
            "opened": 0,
            "recovered": 0,
            "unknown": 0,
        }
