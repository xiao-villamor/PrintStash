"""A Statistics dashboard belongs to one user, and only describes what to read.

Another user's dashboard is invisible: listing leaves it out and a change or
delete answers 404, never 403, so even its existence stays private. Names are
unique per user. Panels are a closed set of shapes, so a panel the dashboard
could not draw is refused when it is saved rather than when it is viewed.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import StatisticsDashboard
from app.modules.analytics.dashboards import (
    MAX_DASHBOARD_PANELS,
    DashboardCreate,
    create_dashboard,
)
from tests.factories.protocols import MakeUser
from tests.integration.conftest import UserHeaders

URL = "/api/v1/analytics/dashboards"
TREND: dict[str, Any] = {
    "id": "prints",
    "kind": "trend",
    "measure": "completed_prints",
    "step": "day",
    "chart": "line",
    "width": 2,
}
CAUSES: dict[str, Any] = {"id": "causes", "kind": "failure_causes", "printer_id": 3}


def _create(
    client: TestClient,
    headers: dict[str, str],
    name: str = "Morning check",
    panels: list[dict[str, Any]] | None = None,
):
    return client.post(
        URL, headers=headers, json={"name": name, "panels": panels or [TREND]}
    )


class TestCreateDashboard:
    def test_returns_the_panels_with_their_defaults(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(client, user_headers(), panels=[TREND, CAUSES])

        assert response.status_code == 201, response.text
        unscoped = {"collection_id": None, "material_type": None}
        assert response.json()["panels"] == [
            {**TREND, **unscoped, "printer_id": None},
            {**CAUSES, **unscoped, "width": 1, "sort_by": "value", "direction": "desc"},
        ]

    def test_trims_the_name(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(client, user_headers(), name="  Costs  ")

        assert response.json()["name"] == "Costs"

    def test_rejects_a_blank_name(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(client, user_headers(), name="   ")

        assert response.status_code == 422, response.text

    def test_rejects_a_name_the_user_already_has(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        _create(client, headers)

        response = _create(client, headers)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "dashboard_name_exists"

    def test_lets_two_users_share_a_name(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        _create(client, user_headers("first"))

        response = _create(client, user_headers("second"))

        assert response.status_code == 201, response.text

    def test_refuses_a_read_only_token(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(client, user_headers(scope="read"))

        assert (response.status_code, response.json()["detail"]) == (
            401,
            "insufficient_scope",
        )

    @pytest.mark.parametrize(
        "panel",
        [
            pytest.param({**TREND, "kind": "gauge"}, id="unknown kind"),
            pytest.param(
                {"id": "x", "kind": "by_printer", "measure": "print_hours"},
                id="print hours per printer",
            ),
            pytest.param({**TREND, "printer_id": 0}, id="printer zero"),
            pytest.param({**TREND, "width": 4}, id="wider than the grid"),
            pytest.param({**TREND, "id": "has space"}, id="malformed id"),
            pytest.param(
                {
                    "id": "x",
                    "kind": "figure",
                    "measure": "completed_prints",
                    "step": "day",
                },
                id="figure with a step",
            ),
        ],
    )
    def test_rejects_a_panel_it_cannot_draw(
        self, client: TestClient, user_headers: UserHeaders, panel: dict[str, Any]
    ) -> None:
        response = _create(client, user_headers(), panels=[panel])

        assert response.status_code == 422, response.text

    def test_keeps_a_catalog_panel_narrowed_to_what_its_metric_supports(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        panel = {
            "id": "cost",
            "kind": "catalog",
            "metric": "effective_cost_per_kg",
            "collection_id": 2,
            "material_type": "PETG",
        }

        response = _create(client, user_headers(), panels=[panel])

        assert response.status_code == 201, response.text
        assert response.json()["panels"][0] == {
            **panel,
            "printer_id": None,
            "width": 1,
            "sort_by": "value",
            "direction": "desc",
        }

    @pytest.mark.parametrize(
        "panel",
        [
            pytest.param(
                {"id": "x", "kind": "catalog", "metric": "print_outcomes"},
                id="metric with its own panel kind",
            ),
            pytest.param(
                {
                    "id": "x",
                    "kind": "catalog",
                    "metric": "library_growth",
                    "printer_id": 1,
                },
                id="filter the metric lacks",
            ),
            pytest.param(
                {"id": "x", "kind": "catalog", "metric": "not_a_metric"},
                id="unknown metric",
            ),
            pytest.param({**CAUSES, "material_type": ""}, id="blank material"),
            pytest.param({**CAUSES, "collection_id": 0}, id="collection zero"),
        ],
    )
    def test_rejects_a_scope_the_panel_cannot_read(
        self, client: TestClient, user_headers: UserHeaders, panel: dict[str, Any]
    ) -> None:
        response = _create(client, user_headers(), panels=[panel])

        assert response.status_code == 422, response.text

    def test_keeps_the_order_a_list_panel_is_sorted_in(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        sorted_causes = {**CAUSES, "sort_by": "name", "direction": "asc"}

        response = _create(client, user_headers(), panels=[sorted_causes])

        assert response.json()["panels"][0]["sort_by"] == "name"
        assert response.json()["panels"][0]["direction"] == "asc"

    @pytest.mark.parametrize(
        "order",
        [
            pytest.param({"sort_by": "colour"}, id="unknown sort"),
            pytest.param({"direction": "up"}, id="unknown direction"),
        ],
    )
    def test_rejects_an_order_it_cannot_apply(
        self, client: TestClient, user_headers: UserHeaders, order: dict[str, str]
    ) -> None:
        response = _create(client, user_headers(), panels=[{**CAUSES, **order}])

        assert response.status_code == 422, response.text

    def test_rejects_an_order_on_a_trend(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(
            client, user_headers(), panels=[{**TREND, "sort_by": "name"}]
        )

        assert response.status_code == 422, response.text

    def test_rejects_two_panels_with_one_id(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = _create(
            client, user_headers(), panels=[TREND, {**CAUSES, "id": "prints"}]
        )

        assert response.status_code == 422, response.text

    def test_rejects_more_panels_than_a_dashboard_holds(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        panels = [
            {**CAUSES, "id": f"p{index}"} for index in range(MAX_DASHBOARD_PANELS + 1)
        ]

        response = _create(client, user_headers(), panels=panels)

        assert response.status_code == 422, response.text


class TestListDashboards:
    def test_lists_dashboards_in_the_order_they_were_made(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        for name in ("Zebra", "Alpha"):
            _create(client, headers, name=name)

        listed = client.get(URL, headers=headers).json()

        assert [row["name"] for row in listed] == ["Zebra", "Alpha"]

    def test_leaves_out_another_users_dashboards(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        _create(client, user_headers("owner"))

        listed = client.get(URL, headers=user_headers("stranger")).json()

        assert listed == []

    def test_requires_a_signed_in_user(self, client: TestClient) -> None:
        response = client.get(URL)

        assert response.status_code == 401, response.text


class TestUpdateDashboard:
    def test_replaces_the_panels(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        created = _create(client, headers).json()

        response = client.patch(
            f"{URL}/{created['id']}", headers=headers, json={"panels": [CAUSES]}
        )

        assert response.status_code == 200, response.text
        assert [panel["id"] for panel in response.json()["panels"]] == ["causes"]

    def test_keeps_the_panels_when_renaming(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        created = _create(client, headers).json()

        renamed = client.patch(
            f"{URL}/{created['id']}", headers=headers, json={"name": "Weekly"}
        ).json()

        assert (renamed["name"], renamed["panels"]) == ("Weekly", created["panels"])

    def test_rejects_renaming_onto_another_of_the_users_dashboards(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        _create(client, headers, name="Costs")
        second = _create(client, headers, name="Quality").json()

        response = client.patch(
            f"{URL}/{second['id']}", headers=headers, json={"name": "Costs"}
        )

        assert response.status_code == 409, response.text

    def test_answers_not_found_for_another_users_dashboard(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        created = _create(client, user_headers("owner")).json()

        response = client.patch(
            f"{URL}/{created['id']}",
            headers=user_headers("stranger"),
            json={"name": "Mine now"},
        )

        assert response.status_code == 404, response.text

    def test_applies_a_change_made_against_the_stored_version(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        created = _create(client, headers).json()

        response = client.patch(
            f"{URL}/{created['id']}",
            headers=headers,
            json={
                "panels": [CAUSES],
                "expected_updated_at": created["updated_at"],
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["updated_at"] > created["updated_at"]

    def test_refuses_a_change_made_against_an_older_version(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        created = _create(client, headers).json()
        url = f"{URL}/{created['id']}"
        client.patch(url, headers=headers, json={"panels": [CAUSES]})

        response = client.patch(
            url,
            headers=headers,
            json={"panels": [TREND], "expected_updated_at": created["updated_at"]},
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "dashboard_changed",
        )
        [stored] = client.get(URL, headers=headers).json()
        assert [panel["id"] for panel in stored["panels"]] == ["causes"]


class TestDeleteDashboard:
    def test_removes_the_dashboard(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        created = _create(client, headers).json()

        response = client.delete(f"{URL}/{created['id']}", headers=headers)

        assert response.status_code == 204, response.text
        assert client.get(URL, headers=headers).json() == []

    def test_answers_not_found_for_another_users_dashboard(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        owner = user_headers("owner")
        created = _create(client, owner).json()

        response = client.delete(
            f"{URL}/{created['id']}", headers=user_headers("stranger")
        )

        assert response.status_code == 404, response.text
        assert len(client.get(URL, headers=owner).json()) == 1

    def test_goes_with_its_owner(
        self, make_user: MakeUser, db_session: Session
    ) -> None:
        # Signed out on purpose: a session would be another row naming the user.
        owner = make_user("leaver")
        assert owner.id is not None
        create_dashboard(db_session, owner.id, DashboardCreate(name="Morning check"))

        db_session.delete(owner)
        db_session.commit()

        assert db_session.exec(select(StatisticsDashboard)).all() == []


OVERVIEW = f"{URL}/overview"


class TestOverview:
    def test_starts_from_the_default_panels(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        body = client.get(OVERVIEW, headers=user_headers()).json()

        assert body["customized"] is False
        assert [panel["kind"] for panel in body["panels"]] == [
            "summary",
            "trend",
            "failure_causes",
            "printers",
        ]

    def test_keeps_the_panels_a_user_sets(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        client.put(OVERVIEW, headers=headers, json={"panels": [CAUSES]})

        body = client.get(OVERVIEW, headers=headers).json()

        assert body["customized"] is True
        assert [panel["id"] for panel in body["panels"]] == ["causes"]

    def test_keeps_one_users_overview_from_another(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        client.put(OVERVIEW, headers=user_headers("owner"), json={"panels": [CAUSES]})

        body = client.get(OVERVIEW, headers=user_headers("stranger")).json()

        assert body["customized"] is False

    def test_returns_to_the_default_when_reset(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        client.put(OVERVIEW, headers=headers, json={"panels": [CAUSES]})

        reset = client.delete(OVERVIEW, headers=headers)

        assert reset.status_code == 200, reset.text
        assert reset.json()["customized"] is False

    def test_rejects_a_panel_it_cannot_draw(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.put(
            OVERVIEW,
            headers=user_headers(),
            json={"panels": [{"id": "x", "kind": "printers", "printer_id": 3}]},
        )

        assert response.status_code == 422, response.text

    def test_refuses_a_read_only_token(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.put(
            OVERVIEW, headers=user_headers(scope="read"), json={"panels": []}
        )

        assert response.status_code == 401, response.text

    def test_is_not_listed_among_the_dashboards(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers()
        client.put(OVERVIEW, headers=headers, json={"panels": [CAUSES]})

        assert client.get(URL, headers=headers).json() == []


COST_PANEL: dict[str, Any] = {
    "id": "delivery",
    "kind": "cost_report",
    "metric": "delivery",
    "scope": "global",
    "days": 93,
    "currency": "JPY",
    "timezone": "Asia/Tokyo",
    "width": 1,
}


class TestCostReportPanel:
    def test_round_trips_config_in_a_mixed_dashboard(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers(is_superuser=True)
        created = _create(client, headers, panels=[TREND, COST_PANEL])
        assert created.status_code == 201, created.text
        stored = {
            **COST_PANEL,
            "metric": "period_expenses",
            "days": 1,
            "currency": "EUR",
        }
        updated = client.patch(
            f"{URL}/{created.json()['id']}",
            headers=headers,
            json={"panels": [TREND, stored]},
        )
        assert updated.status_code == 200, updated.text
        [dashboard] = client.get(URL, headers=headers).json()
        assert dashboard["panels"] == [
            {**TREND, "printer_id": None, "collection_id": None, "material_type": None},
            stored,
        ]

    def test_round_trips_config_in_the_overview(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        headers = user_headers(is_superuser=True)
        saved = client.put(OVERVIEW, headers=headers, json={"panels": [COST_PANEL]})

        assert saved.status_code == 200, saved.text
        assert client.get(OVERVIEW, headers=headers).json() == {
            "customized": True,
            "panels": [COST_PANEL],
        }

    @pytest.mark.parametrize(
        "invalid",
        [
            {"metric": "physical_meter"},
            {"scope": "collection"},
            {"days": 0},
            {"days": 94},
            {"days": True},
            {"days": 7.5},
            {"currency": "eur"},
            {"currency": "EUR/USD"},
            {"timezone": "Europe/Unknown"},
            {"timezone": "../UTC"},
            {"collection_id": None},
            {"printer_id": 1},
            {"material_type": "PETG"},
            {"amount": "5.00"},
        ],
    )
    def test_refuses_unsupported_report_config(
        self, client: TestClient, user_headers: UserHeaders, invalid: dict[str, Any]
    ) -> None:
        response = _create(
            client, user_headers(is_superuser=True), panels=[{**COST_PANEL, **invalid}]
        )

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize(
        ("size", "status"),
        [(MAX_DASHBOARD_PANELS, 201), (MAX_DASHBOARD_PANELS + 1, 422)],
    )
    def test_obeys_the_dashboard_panel_limit(
        self, client: TestClient, user_headers: UserHeaders, size: int, status: int
    ) -> None:
        panels = [{**COST_PANEL, "id": f"report-{index}"} for index in range(size)]
        response = _create(client, user_headers(is_superuser=True), panels=panels)

        assert response.status_code == status, response.text
