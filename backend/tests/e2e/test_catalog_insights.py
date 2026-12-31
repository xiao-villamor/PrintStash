"""Collection visibility and confirmed maintenance through public insight commands."""

from datetime import timedelta

import pytest
from sqlmodel import col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import InsightKind, NotificationDelivery, NotificationEventType
from app.modules.administration.runtime_config import set_notifications_enabled
from app.modules.analytics.catalog_findings import reconcile_catalog
from app.modules.analytics.insight_buckets import InsightDay
from app.modules.analytics.insight_catalog import ComparisonFinding, InsightComparison
from app.modules.analytics.insight_subscriptions import notify_opened_insights
from app.modules.analytics.operational_insights import (
    IdlePrinterEvidence,
    OperationalEvaluation,
    OperationalFinding,
    SpoolShortageEvidence,
)
from tests.factories import (
    build_collection,
    build_model,
    build_notification_channel,
    build_printer,
)
from tests.factories.identity import bearer, build_user, grant_collection_role

_PATH = "/api/v1/analytics/insights"


def _finding(session, kind, *, model_id=None, printer_id=None, label="", daily=True):
    at = utcnow()
    buckets = (
        (
            InsightDay(at.date() - timedelta(days=3), 35, 35),
            InsightDay(at.date() - timedelta(days=1), 5, 0),
        )
        if daily
        else ()
    )
    comparison = InsightComparison(
        kind, printer_id, model_id, label, 40, 35, 40, 2, buckets
    )
    reconcile_catalog(
        session,
        at,
        [ComparisonFinding(comparison, 0.001)],
        OperationalEvaluation(frozenset(), []),
    )
    session.commit()
    return at


def _series(metric, finding):
    return (
        f"/api/v1/analytics/metrics/{metric}/series",
        {"insight_id": finding["id"], "observed_through": finding["observed_through"]},
    )


class TestCatalogInsights:
    @pytest.mark.asyncio
    async def test_removes_evidence_on_collection_revocation(self, api, e2e_db):
        viewer = build_user(e2e_db)
        private = build_collection(e2e_db)
        model = build_model(e2e_db, collection=private)
        grant = grant_collection_role(e2e_db, viewer, private)
        _finding(e2e_db, InsightKind.COST_DRIFT, model_id=model.id, label="EUR")
        headers = bearer(viewer)
        response = await api.get(_PATH, headers=headers)
        assert response.status_code == 200, response.text
        [finding] = response.json()
        assert finding["reference"]["denominator"] == 40
        route, params = _series("print_cost", finding)
        series = await api.get(route, params=params, headers=headers)
        assert series.status_code == 200, series.text
        assert [row["values"]["observation"] for row in series.json()["rows"]] == [
            {"numerator": 35, "denominator": 35, "n": 35},
            {"numerator": 0, "denominator": 5, "n": 5},
        ]

        e2e_db.delete(grant)
        e2e_db.commit()

        assert (await api.get(_PATH, headers=headers)).json() == []
        assert (await api.get(route, params=params, headers=headers)).status_code == 404
        edit = await api.put(
            f"{_PATH}/{finding['id']}/feedback",
            headers=headers,
            json={"action": "rate", "helpful": True, "opened_at": finding["opened_at"]},
        )
        assert edit.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("parameter", "value", "status"),
        [
            ("observed_through", "2020-06-01T10:00:00Z", 409),
            ("observed_through", "2020-06-01T10:00:00", 422),
            ("observed_through", None, 422),
            ("insight_id", None, 422),
            ("material_type", "PETG", 422),
            ("tz", "Europe/Madrid", 422),
        ],
    )
    async def test_rejects_conflicting_evidence_selectors(
        self, api, superuser_headers, e2e_db, parameter, value, status
    ):
        model = build_model(e2e_db)
        _finding(e2e_db, InsightKind.COST_DRIFT, model_id=model.id)
        [finding] = (await api.get(_PATH, headers=superuser_headers)).json()
        route, params = _series("print_cost", finding)
        if value is None:
            params.pop(parameter)
        else:
            params[parameter] = value

        response = await api.get(route, params=params, headers=superuser_headers)

        assert response.status_code == status, response.text

    @pytest.mark.asyncio
    async def test_rejects_an_unrelated_metric(self, api, superuser_headers, e2e_db):
        model = build_model(e2e_db)
        _finding(e2e_db, InsightKind.COST_DRIFT, model_id=model.id)
        [finding] = (await api.get(_PATH, headers=superuser_headers)).json()
        route, params = _series("success_rate", finding)

        response = await api.get(route, params=params, headers=superuser_headers)

        assert response.status_code == 404, response.text

    @pytest.mark.asyncio
    async def test_legacy_finding_has_no_captured_series(
        self, api, superuser_headers, e2e_db
    ):
        model = build_model(e2e_db)
        _finding(e2e_db, InsightKind.COST_DRIFT, model_id=model.id, daily=False)
        [finding] = (await api.get(_PATH, headers=superuser_headers)).json()
        route, params = _series("print_cost", finding)

        response = await api.get(route, params=params, headers=superuser_headers)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("evidence", "metric", "value"),
        [
            (
                IdlePrinterEvidence(queued=4, observed_idle_seconds=30),
                "printer_utilization",
                30,
            ),
            (
                SpoolShortageEvidence(
                    spool_id=3, queued=3, required_grams=150, remaining_grams=100
                ),
                "spool_consumption",
                150,
            ),
        ],
    )
    async def test_returns_the_recorded_operational_measurement(
        self, api, superuser_headers, e2e_db, evidence, metric, value
    ):
        through = utcnow()
        printer = build_printer(e2e_db)
        reconcile_catalog(
            e2e_db,
            through,
            [],
            OperationalEvaluation(
                frozenset({evidence.kind}),
                [OperationalFinding(printer.id, "subject", evidence)],
            ),
        )
        e2e_db.commit()
        [finding] = (await api.get(_PATH, headers=superuser_headers)).json()
        route, params = _series(metric, finding)

        response = await api.get(route, params=params, headers=superuser_headers)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == [
            {
                "keys": {"bucket": through.date().isoformat()},
                "n": 1,
                "values": {"observation": {"value": value, "n": 1}},
            }
        ]

    @pytest.mark.asyncio
    async def test_limits_fleet_findings_to_administrators(self, api, e2e_db):
        viewer = build_user(e2e_db)
        printer = build_printer(e2e_db)
        _finding(e2e_db, InsightKind.PRINTER_DEGRADATION, printer_id=printer.id)

        report = await api.get(_PATH, headers=bearer(viewer))

        assert report.status_code == 200
        assert report.json() == []

    @pytest.mark.asyncio
    async def test_confirms_one_maintenance_window_on_replay(
        self, api, superuser_headers, e2e_db
    ):
        printer = build_printer(e2e_db)
        now = _finding(
            e2e_db, InsightKind.MAINTENANCE_DRIFT, printer_id=printer.id, label="nozzle"
        )
        [finding] = (await api.get(_PATH, headers=superuser_headers)).json()
        body = {
            "confirmed": True,
            "observed_through": finding["observed_through"],
            "starts_at": ensure_utc(now + timedelta(hours=1)).isoformat(),
            "ends_at": ensure_utc(now + timedelta(hours=2)).isoformat(),
        }
        path = f"{_PATH}/{finding['id']}/maintenance"

        initial = await api.put(path, headers=superuser_headers, json=body)
        replayed = await api.put(path, headers=superuser_headers, json=body)

        assert initial.status_code == replayed.status_code == 200, initial.text
        assert initial.json() == replayed.json()
        [updated] = (await api.get(_PATH, headers=superuser_headers)).json()
        assert updated["maintenance_window_id"] == initial.json()["id"]


class TestInsightNotifications:
    @pytest.mark.asyncio
    async def test_respects_channel_opt_in_for_each_kind(
        self, api, superuser_headers, e2e_db
    ):
        set_notifications_enabled(e2e_db, True)
        enabled = build_notification_channel(e2e_db)
        different = build_notification_channel(e2e_db)
        _finding(
            e2e_db, InsightKind.PRINTER_DEGRADATION, printer_id=build_printer(e2e_db).id
        )
        for channel, kind in (
            (enabled, "printer_degradation"),
            (different, "thermal_instability"),
        ):
            response = await api.put(
                f"/api/v1/analytics/insight-subscriptions/{channel.id}/{kind}",
                headers=superuser_headers,
                json={"enabled": True},
            )
            assert response.status_code == 204, response.text
        now = _finding(
            e2e_db, InsightKind.PRINTER_DEGRADATION, printer_id=build_printer(e2e_db).id
        )

        notify_opened_insights(e2e_db, now)
        e2e_db.commit()

        deliveries = e2e_db.exec(
            select(NotificationDelivery).where(
                col(NotificationDelivery.event_type)
                == NotificationEventType.ANALYTICS_INSIGHT
            )
        ).all()
        assert [row.channel_id for row in deliveries] == [enabled.id]
