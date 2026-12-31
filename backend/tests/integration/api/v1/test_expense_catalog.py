"""Financial catalog, period expenses and compatible Artifact budget writes."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.models import CollectionRole, FileType
from app.modules.administration import runtime_config
from app.modules.printing.production_costing import launch_job_cost
from tests.factories import (
    bearer,
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_printer_profile,
    build_user,
)

ESTIMATE = {
    "pieces": 4,
    "print_minutes": 30,
    "materials": [{"name": "PLA", "grams": 100, "cost_per_kg": 20}],
    "printer": None,
    "pricing": {"margin_percent": 15, "tax_percent": 0},
}
BUDGET = {
    "commission_rate": "0.05",
    "lines": [
        {
            "scope": "lot",
            "source": "manual",
            "line": {
                "kind": "fixed",
                "category": "labor",
                "label": "Setup",
                "amount": "14",
            },
        }
    ],
}


def edit_headers(
    headers: dict[str, str], model_id: int, snapshot: dict
) -> dict[str, str]:
    return headers | {
        "If-Match": f'"model-{model_id}-e{snapshot["edit_epoch"]}-v{snapshot["edit_version"]}"',
        "X-PrintStash-Edit-Contract": "conditional-v1",
    }


ITEMS = "/api/v1/expense-items"
PERIODS = "/api/v1/expense-periods"
TEMPLATE = {
    "currency": "USD",
    "scopes": ["lot", "period"],
    "effective_from": "2025-01-01T00:00:00Z",
    "line": {
        "kind": "fixed",
        "category": "overhead",
        "label": "Workshop lease",
        "amount": "14",
    },
}
PERIOD = {
    "currency": "USD",
    "reference": "Workshop December",
    "starts_at": "2026-12-01T00:00:00Z",
    "ends_at": "2027-01-01T00:00:00Z",
    "effective_at": "2026-12-01T10:00:00+01:00",
}


def command(headers: dict[str, str], key: str) -> dict[str, str]:
    return headers | {"Idempotency-Key": key}


@pytest.fixture
def template_item(client: TestClient, auth_headers: dict[str, str]) -> dict:
    response = client.post(ITEMS, json=TEMPLATE, headers=command(auth_headers, "lease"))
    assert response.status_code == 201, response.text
    return response.json()


def revise(version: int, amount: str = "100", **template_changes: object) -> dict:
    return {
        "action": "revise",
        "version": version,
        "template": (TEMPLATE | template_changes)
        | {
            "line": TEMPLATE["line"] | {"amount": amount},
            "effective_from": template_changes.get("effective_from"),
        },
    }


def select_catalog(item_id: int, *, scope: str = "lot", version: int = 1) -> dict:
    return {"source": "catalog", "scope": scope, "item_id": item_id, "version": version}


@pytest.fixture
def artifact_budget_target(db_session: Session) -> tuple[str, int]:
    model = build_model(db_session)
    assert model.id is not None
    artifact = build_file(db_session, model, file_type=FileType.STL)
    return f"/api/v1/files/{artifact.id}/production-cost", model.id


def budget_request(item_id: int) -> dict:
    return {
        "budget_version": 2,
        "estimate": ESTIMATE,
        "budget": BUDGET | {"lines": [select_catalog(item_id)]},
    }


class TestExpenseCatalog:
    @pytest.mark.parametrize("estimate", [None, ESTIMATE])
    def test_old_client_cannot_replace_or_clear_v2(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        estimate: dict | None,
    ) -> None:
        model = build_model(db_session)
        assert model.id is not None
        artifact = build_file(
            db_session,
            model,
            file_type=FileType.STL,
            production_estimate=ESTIMATE
            | {
                "currency": "USD",
                "budget_version": 2,
                "budget": {
                    "commission_rate": "0.05",
                    "currency_exponent": 2,
                    "lines": [
                        {
                            "scope": "lot",
                            "source": "manual",
                            "currency": "USD",
                            "effective_at": "2025-01-01T00:00:00Z",
                            "actor_id": 1,
                            "line": BUDGET["lines"][0]["line"],
                        }
                    ],
                },
            },
        )
        url = f"/api/v1/files/{artifact.id}/production-cost"
        headers = edit_headers(
            auth_headers,
            model.id,
            {"edit_epoch": model.edit_epoch, "edit_version": model.edit_version},
        )

        refused = client.put(url, headers=headers, json={"estimate": estimate})

        assert refused.status_code == 412, refused.text
        assert refused.json()["detail"] == "artifact_budget_version_required"
        saved = client.get(url, headers=auth_headers).json()
        assert saved["estimate"]["budget"]["lines"][0]["line"]["amount"] == "14"
        assert saved["edit_version"] == model.edit_version

    def test_snapshot_freezes_power_with_zero_tariff(self, db_session: Session) -> None:
        profile = build_printer_profile(
            db_session,
            expenses={
                "acquisition_cost": 500,
                "lifetime_hours": 1000,
                "lifetime_maintenance": 100,
                "power_watts": 200,
                "electricity_per_kwh": 0,
                "extra_per_hour": 1,
            },
        )
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session, build_model(db_session), filename="test.gcode"
        )
        job = build_print_job(db_session, artifact, printer=printer)

        launch_job_cost(db_session, printer, job, artifact)

        assert job.production_rates is not None
        assert job.production_rates["power_watts"] == 200
        assert job.production_rates["electricity_per_kwh"] == 0

    @pytest.mark.parametrize(
        ("method", "path", "payload"),
        [
            ("GET", ITEMS, None),
            ("GET", f"{ITEMS}/1/versions", None),
            ("GET", PERIODS, None),
            ("GET", f"{PERIODS}/1", None),
            ("POST", ITEMS, TEMPLATE),
            ("POST", PERIODS, PERIOD | {"lines": [select_catalog(1, scope="period")]}),
            ("PATCH", f"{ITEMS}/1", {"action": "archive", "version": 1}),
        ],
    )
    def test_financial_operations_require_admin(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        path: str,
        payload: dict | None,
    ) -> None:
        member = build_user(db_session)
        assert client.request(method, path, json=payload).status_code == 401
        denied = client.request(
            method, path, json=payload, headers=command(bearer(member), "test")
        )
        assert denied.status_code == 403, denied.text

    @pytest.mark.parametrize(
        ("path", "payload"),
        [
            (ITEMS, TEMPLATE),
            (PERIODS, PERIOD | {"lines": [select_catalog(1, scope="period")]}),
        ],
    )
    def test_financial_post_requires_write_scope(
        self, client: TestClient, db_session: Session, path: str, payload: dict
    ) -> None:
        admin = build_user(db_session, superuser=True)
        response = client.post(
            path, json=payload, headers=command(bearer(admin, scope="read"), "readonly")
        )
        assert response.status_code == 401, response.text

    def test_catalog_edits_use_one_version(
        self,
        threaded_hub_db: None,
        client: TestClient,
        template_item: dict,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        competitor = bearer(build_user(db_session, superuser=True), scope="admin")
        item_url = f"{ITEMS}/{template_item['id']}"
        start = Barrier(2)

        def send(headers: dict[str, str], price: str) -> int:
            start.wait(timeout=10)
            return client.patch(
                item_url, json=revise(1, price), headers=command(headers, "revise")
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(copy_context().run, send, auth_headers, "20")
            second = pool.submit(copy_context().run, send, competitor, "21")
            codes = sorted([first.result(timeout=30), second.result(timeout=30)])

        assert codes == [200, 412]
        history = client.get(item_url + "/versions", headers=auth_headers).json()
        assert [version["version"] for version in history["items"]] == [1, 2]
        assert history["items"][0]["line"]["amount"] == "14.000000"

    @pytest.mark.parametrize(
        "scopes",
        [["piece", "shipment"], ["attempt", "piece", "lot", "shipment", "period"]],
    )
    def test_catalog_history_preserves_template_classification(
        self, client: TestClient, auth_headers: dict[str, str], scopes: list[str]
    ) -> None:
        template = TEMPLATE | {"scopes": scopes[::-1]}
        created = client.post(
            ITEMS, json=template, headers=command(auth_headers, "lease")
        )
        assert created.status_code == 201, created.text

        history = client.get(
            f"{ITEMS}/{created.json()['id']}/versions", headers=auth_headers
        )

        assert history.status_code == 200, history.text
        [revision] = history.json()["items"]
        assert revision["line"]["category"] == "overhead"
        assert revision["scopes"] == scopes

    def test_catalog_replays_original_receipt(
        self,
        client: TestClient,
        template_item: dict,
        auth_headers: dict[str, str],
    ) -> None:
        item_url = f"{ITEMS}/{template_item['id']}"
        updated = client.patch(
            item_url, json=revise(1), headers=command(auth_headers, "revise")
        )
        assert updated.status_code == 200, updated.text
        archived = client.patch(
            item_url,
            json={"action": "archive", "version": 2},
            headers=command(auth_headers, "archive"),
        )
        assert archived.status_code == 200, archived.text
        assert archived.json()["archived_at"] is not None
        assert archived.json()["version"] == 3

        assert (
            client.post(
                ITEMS, json=TEMPLATE, headers=command(auth_headers, "lease")
            ).json()
            == template_item
        )
        assert (
            client.patch(
                item_url, json=revise(1), headers=command(auth_headers, "revise")
            ).json()
            == updated.json()
        )
        conflict = client.patch(
            item_url, json=revise(1, "999"), headers=command(auth_headers, "revise")
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "expense_idempotency_conflict"
        assert client.get(item_url, headers=auth_headers).json() == archived.json()

    def test_catalog_searches_names_outside_ascii(
        self, client: TestClient, template_item: dict, auth_headers: dict[str, str]
    ) -> None:
        rent = client.post(
            ITEMS,
            json=TEMPLATE | {"line": TEMPLATE["line"] | {"label": "Аренда"}},
            headers=command(auth_headers, "rent"),
        )
        assert rent.status_code == 201, rent.text

        found = client.get(ITEMS, params={"q": "аренда"}, headers=auth_headers).json()

        assert [row["id"] for row in found["items"]] == [rent.json()["id"]]

    def test_catalog_filters_current_versions(
        self, client: TestClient, template_item: dict, auth_headers: dict[str, str]
    ) -> None:
        other = client.post(
            ITEMS, json=TEMPLATE, headers=command(auth_headers, "lease-2")
        ).json()
        item_url = f"{ITEMS}/{template_item['id']}"
        scheduled = client.patch(
            item_url,
            json=revise(1, effective_from="2099-01-01T00:00:00Z"),
            headers=command(auth_headers, "scheduled"),
        )
        assert scheduled.status_code == 200, scheduled.text
        params = {"q": "WORKSHOP", "category": "overhead", "limit": 1}

        page = client.get(ITEMS, params=params, headers=auth_headers).json()
        assert page["items"][0]["revision"]["version"] == 1
        assert page["next_cursor"] == template_item["id"]
        next_page = client.get(
            ITEMS, params=params | {"cursor": page["next_cursor"]}, headers=auth_headers
        ).json()
        assert [row["id"] for row in next_page["items"]] == [other["id"]]
        assert next_page["next_cursor"] is None
        future = client.get(
            ITEMS, params=params | {"at": "2099-01-01T00:00:00Z"}, headers=auth_headers
        ).json()
        assert future["items"][0]["revision"]["version"] == 2

        archived = client.patch(
            item_url,
            json={"action": "archive", "version": 2},
            headers=command(auth_headers, "archive"),
        )
        assert archived.status_code == 200
        active = client.get(ITEMS, headers=auth_headers).json()
        assert [row["id"] for row in active["items"]] == [other["id"]]
        all_items = client.get(
            ITEMS, params={"include_archived": True}, headers=auth_headers
        ).json()
        assert all_items["items"][0]["archived_at"] is not None
        assert (
            client.get(ITEMS, params={"q": "%"}, headers=auth_headers).json()["items"]
            == []
        )
        assert (
            client.get(
                ITEMS, params={"category": "custom"}, headers=auth_headers
            ).json()["items"]
            == []
        )

    def test_upcoming_lists_templates_before_their_first_price(
        self, client: TestClient, template_item: dict, auth_headers: dict[str, str]
    ) -> None:
        tonight = client.post(
            ITEMS,
            json=TEMPLATE | {"effective_from": "2099-12-30T20:00:00Z"},
            headers=command(auth_headers, "tonight"),
        )
        assert tonight.status_code == 201, tonight.text
        later = client.patch(
            f"{ITEMS}/{tonight.json()['id']}",
            json=revise(1, "120", effective_from="2099-12-31T20:00:00Z"),
            headers=command(auth_headers, "later"),
        )
        assert later.status_code == 200, later.text
        afternoon = {"at": "2099-12-30T17:40:00Z"}

        current = client.get(ITEMS, params=afternoon, headers=auth_headers).json()
        upcoming = client.get(
            ITEMS, params=afternoon | {"upcoming": True}, headers=auth_headers
        ).json()

        assert [row["id"] for row in current["items"]] == [template_item["id"]]
        assert [
            (row["id"], row["revision"]["version"], row["revision"]["effective_from"])
            for row in upcoming["items"]
        ] == [(tonight.json()["id"], 1, "2099-12-30T20:00:00Z")]

    def test_upcoming_is_empty_once_the_price_applies(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        created = client.post(
            ITEMS,
            json=TEMPLATE | {"effective_from": "2099-12-30T20:00:00Z"},
            headers=command(auth_headers, "tonight"),
        )
        assert created.status_code == 201, created.text

        response = client.get(
            ITEMS,
            params={"at": "2099-12-30T20:00:00Z", "upcoming": True},
            headers=auth_headers,
        )

        assert response.json()["items"] == []

    def test_periods_search_references_outside_ascii(
        self, client: TestClient, template_item: dict, auth_headers: dict[str, str]
    ) -> None:
        created = client.post(
            PERIODS,
            json=PERIOD
            | {
                "reference": "Декабрь",
                "lines": [select_catalog(template_item["id"], scope="period")],
            },
            headers=command(auth_headers, "reference"),
        )
        assert created.status_code == 201, created.text

        page = client.get(PERIODS, params={"q": "декабрь"}, headers=auth_headers).json()

        assert [row["id"] for row in page["items"]] == [created.json()["id"]]

    def test_period_keeps_original_expense(
        self, client: TestClient, template_item: dict, auth_headers: dict[str, str]
    ) -> None:
        item_id = template_item["id"]
        payload = PERIOD | {
            "lines": [
                select_catalog(item_id, scope="period") | {"note": "Invoice received"}
            ]
        }
        created = client.post(
            PERIODS, json=payload, headers=command(auth_headers, "december")
        )
        assert created.status_code == 201, created.text
        receipt = created.json()
        assert receipt["total"] == "14.000000"
        assert receipt["effective_at"] == "2026-12-01T09:00:00Z"
        assert receipt["lines"][0]["expense"]["item_id"] == item_id
        assert receipt["lines"][0]["expense"]["version"] == 1
        assert receipt["lines"][0]["expense"]["note"] == "Invoice received"

        changed = client.patch(
            f"{ITEMS}/{item_id}",
            json=revise(1, currency="EUR"),
            headers=command(auth_headers, "revise"),
        )
        assert changed.status_code == 200, changed.text
        loaded = client.get(f"{PERIODS}/{receipt['id']}", headers=auth_headers)
        assert loaded.json() == receipt
        replayed = client.post(
            PERIODS, json=payload, headers=command(auth_headers, "december")
        )
        assert replayed.json() == receipt
        page = client.get(
            PERIODS, params={"currency": "USD", "q": "december"}, headers=auth_headers
        )
        assert page.json() == {"items": [receipt], "next_cursor": None}

    @pytest.mark.parametrize(
        ("case", "status", "code"),
        [
            ("scope", 422, "expense_scope_mismatch"),
            ("version", 412, "expense_item_unavailable"),
            ("currency", 422, "expense_currency_mismatch"),
            ("interval", 422, None),
            ("overflow", 422, "expense_period_invalid"),
        ],
    )
    def test_period_rejects_incompatible_line(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        case: str,
        status: int,
        code: str | None,
    ) -> None:
        template = TEMPLATE | {"scopes": ["lot"]} if case == "scope" else TEMPLATE
        added = client.post(
            ITEMS, json=template, headers=command(auth_headers, "setup")
        )
        assert added.status_code == 201, added.text
        line = select_catalog(
            added.json()["id"], scope="period", version=2 if case == "version" else 1
        )
        payload = PERIOD | {"lines": [line]}
        if case == "currency":
            payload["currency"] = "EUR"
        elif case == "interval":
            payload["effective_at"] = PERIOD["ends_at"]
        elif case == "overflow":
            line = {
                "source": "manual",
                "scope": "period",
                "line": TEMPLATE["line"] | {"amount": "9223372036854.775807"},
            }
            payload["lines"] = [line, line]

        response = client.post(
            PERIODS, json=payload, headers=command(auth_headers, "period")
        )

        assert response.status_code == status, response.text
        if code is not None:
            assert response.json()["detail"] == code
        assert client.get(PERIODS, headers=auth_headers).json()["items"] == []
        retry = PERIOD | {
            "lines": [{"source": "manual", "scope": "period", "line": TEMPLATE["line"]}]
        }
        assert (
            client.post(
                PERIODS, json=retry, headers=command(auth_headers, "period")
            ).status_code
            == 201
        )

    def test_budget_preview_preserves_copy(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        template_item: dict,
        artifact_budget_target: tuple[str, int],
        db_session: Session,
    ) -> None:
        url, model_id = artifact_budget_target
        item_id = template_item["id"]
        payload = budget_request(item_id)
        preview = client.post(url + "/preview", headers=auth_headers, json=payload)
        assert preview.status_code == 200, preview.text
        quote = preview.json()
        assert quote["costs"]["budget"]["base_cost"] == "16.000000"
        assert quote["costs"]["budget"]["price_before_tax"] == "20.000000"
        assert quote["costs"]["budget"]["commission"] == "1.000000"
        assert quote["costs"]["budget"]["margin"] == "3.000000"
        assert client.get(url, headers=auth_headers).json()["estimate"] is None

        saved = client.put(
            url,
            json=payload | {"preview_hash": quote["preview_hash"]},
            headers=edit_headers(auth_headers, model_id, quote),
        )
        assert saved.status_code == 200, saved.text
        snapshot = saved.json()["estimate"]
        assert snapshot["budget"]["lines"][0]["item_id"] == item_id
        assert snapshot["budget"]["lines"][0]["version"] == 1
        assert (
            client.patch(
                f"{ITEMS}/{item_id}",
                json=revise(1, currency="EUR"),
                headers=command(auth_headers, "currency-v2"),
            ).status_code
            == 200
        )
        config = runtime_config.get_config(db_session)
        config.currency = "EUR"
        db_session.add(config)
        db_session.commit()

        reopened = client.get(url, headers=auth_headers).json()
        assert reopened["currency"] == "EUR"
        assert reopened["estimate"] == snapshot
        assert reopened["estimate"]["currency"] == "USD"
        assert reopened["costs"] == saved.json()["costs"]
        adjusted = client.post(url + "/preview", headers=auth_headers, json=payload)
        assert adjusted.status_code == 200, adjusted.text
        assert adjusted.json()["estimate"] == snapshot

    @pytest.mark.parametrize("stale", ["template", "model", "new-etag", "hash"])
    def test_budget_refuses_stale_preview(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        template_item: dict,
        artifact_budget_target: tuple[str, int],
        stale: str,
    ) -> None:
        url, model_id = artifact_budget_target
        item_id = template_item["id"]
        payload = budget_request(item_id)
        preview = client.post(url + "/preview", headers=auth_headers, json=payload)
        assert preview.status_code == 200, preview.text
        quote = preview.json()
        headers = edit_headers(auth_headers, model_id, quote)
        expected_version = quote["edit_version"]
        if stale == "template":
            changed = client.patch(
                f"{ITEMS}/{item_id}",
                json=revise(1),
                headers=command(auth_headers, "changed"),
            )
            assert changed.status_code == 200, changed.text
        elif stale in {"model", "new-etag"}:
            changed = client.put(url, headers=headers, json={"estimate": None})
            assert changed.status_code == 200, changed.text
            expected_version = changed.json()["edit_version"]
            if stale == "new-etag":
                headers = edit_headers(auth_headers, model_id, changed.json())
        token = "1" * 64 if stale == "hash" else quote["preview_hash"]

        rejected = client.put(
            url, headers=headers, json=payload | {"preview_hash": token}
        )

        assert rejected.status_code == 412, rejected.text
        current = client.get(url, headers=auth_headers).json()
        assert current["estimate"] is None
        assert current["edit_version"] == expected_version

    @pytest.mark.parametrize(
        ("role", "expected"), [(CollectionRole.VIEW, 403), (CollectionRole.EDIT, 403)]
    )
    def test_budget_preview_protects_catalog(
        self,
        client: TestClient,
        template_item: dict,
        db_session: Session,
        role: CollectionRole,
        expected: int,
        grant_role: Callable,
    ) -> None:
        collection = build_collection(db_session)
        user = build_user(db_session)
        grant_role(user, collection, role)
        artifact = build_file(
            db_session,
            build_model(db_session, collection=collection),
            file_type=FileType.STL,
        )
        url = f"/api/v1/files/{artifact.id}/production-cost"
        headers = bearer(user)
        assert client.get(url, headers=headers).status_code == 200
        assert (
            client.post(
                url + "/preview", json=budget_request(template_item["id"])
            ).status_code
            == 401
        )
        denied = client.post(
            url + "/preview", json=budget_request(template_item["id"]), headers=headers
        )
        assert denied.status_code == expected
        detail = (
            "admin_required"
            if role == CollectionRole.EDIT
            else "collection_permission_denied"
        )
        assert denied.json()["detail"] == detail

    @pytest.mark.parametrize(
        ("variant", "usage", "expected"),
        [
            (
                {
                    "kind": "unit",
                    "quantity": "1",
                    "unit": "portion",
                    "indivisible": True,
                    "unit_price": "1.25",
                },
                {"kind": "unit", "quantity": "3"},
                "3.750000",
            ),
            (
                {"kind": "duration", "minutes": "60", "hourly_rate": "8.00"},
                {"kind": "duration", "minutes": "15"},
                "2.000000",
            ),
        ],
    )
    def test_period_uses_frozen_catalog_rate(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        variant: dict,
        usage: dict,
        expected: str,
    ) -> None:
        added = client.post(
            ITEMS,
            json=TEMPLATE
            | {
                "line": {"category": "overhead", "label": "Workshop", **variant},
                "currency": "KWD",
            },
            headers=command(auth_headers, "rate"),
        )
        assert added.status_code == 201, added.text
        item_id = added.json()["id"]
        payload = PERIOD | {
            "currency": "KWD",
            "lines": [select_catalog(item_id, scope="period") | {"usage": usage}],
        }

        created = client.post(
            PERIODS, json=payload, headers=command(auth_headers, "kwd")
        )

        assert created.status_code == 201, created.text
        receipt = created.json()
        assert receipt["currency_exponent"] == 3
        assert receipt["total"] == expected
        assert receipt["lines"][0]["position"] == 1
        assert receipt["lines"][0]["expense"]["version"] == 1

    @pytest.mark.parametrize(
        ("usage", "detail"),
        [
            ({"kind": "unit", "quantity": "1.5"}, "expense_usage_invalid"),
            ({"kind": "duration", "minutes": "15"}, "expense_usage_mismatch"),
        ],
    )
    def test_period_rejects_invalid_catalog_usage(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        usage: dict,
        detail: str,
    ) -> None:
        added = client.post(
            ITEMS,
            json=TEMPLATE
            | {
                "line": {
                    "category": "overhead",
                    "label": "Workshop",
                    "kind": "unit",
                    "quantity": "1",
                    "unit": "portion",
                    "indivisible": True,
                    "unit_price": "1",
                },
            },
            headers=command(auth_headers, "unit"),
        )
        assert added.status_code == 201, added.text
        payload = PERIOD | {
            "lines": [
                select_catalog(added.json()["id"], scope="period") | {"usage": usage}
            ],
        }

        refused = client.post(
            PERIODS, json=payload, headers=command(auth_headers, "bad-usage")
        )

        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == detail
        assert client.get(PERIODS, headers=auth_headers).json()["items"] == []

    @pytest.mark.parametrize("scope", ["period", "shipment"])
    def test_budget_refuses_non_artifact_expenses(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        artifact_budget_target: tuple[str, int],
        scope: str,
    ) -> None:
        url, _ = artifact_budget_target
        line = BUDGET["lines"][0] | {"scope": scope}
        payload = {
            "budget_version": 2,
            "estimate": ESTIMATE,
            "budget": BUDGET | {"lines": [line]},
        }

        preview = client.post(url + "/preview", headers=auth_headers, json=payload)

        assert preview.status_code == 422, preview.text
        assert client.get(url, headers=auth_headers).json()["estimate"] is None

    def test_expense_version_constraints_have_distinct_names(
        self,
    ) -> None:
        from sqlalchemy import UniqueConstraint
        from sqlmodel import SQLModel

        table = SQLModel.metadata.tables["expense_versions"]
        names = [c.name for c in table.constraints if isinstance(c, UniqueConstraint)]
        assert len(set(names)) == len(names)
