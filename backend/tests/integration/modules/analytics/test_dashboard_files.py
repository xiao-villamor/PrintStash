"""A dashboard travels as a file that says what its ids meant.

A panel names a printer or collection by id, and the same id is another
machine on another installation. So a file carries names beside ids, a preview
proposes the one subject here each name can only mean, and an import is refused
until every subject has a decision. Neither a name nor an id grants access:
what the caller cannot see is neither named in a file nor accepted as a target.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import CollectionRole, PrinterRole
from tests.factories import grant_collection_role, grant_printer_role
from tests.factories.protocols import MakeCollection, MakePrinter, MakeUser
from tests.integration.conftest import HeadersFor, UserHeaders

URL = "/api/v1/analytics/dashboards"
IMPORT = f"{URL}/import"
PREVIEW = f"{IMPORT}/preview"


def causes(panel_id: str = "causes", **scope: Any) -> dict[str, Any]:
    return {"id": panel_id, "kind": "failure_causes", **scope}


def dashboard_file(*panels: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {
        "format": "printstash.statistics-dashboard",
        "version": 1,
        "name": "Workshop",
        "panels": list(panels),
        **fields,
    }


def create(client: TestClient, headers: dict[str, str], *panels: dict[str, Any]) -> int:
    response = client.post(
        URL, headers=headers, json={"name": "Workshop", "panels": list(panels)}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


class TestAccess:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/v1/analytics/dashboards/1/export"),
            ("GET", "/api/v1/analytics/dashboards/overview/export"),
            ("POST", "/api/v1/analytics/dashboards/import/preview"),
            ("POST", "/api/v1/analytics/dashboards/import"),
        ],
    )
    def test_requires_a_signed_in_user(
        self, client: TestClient, method: str, path: str
    ) -> None:
        assert client.request(method, path).status_code == 401


class TestExportDashboard:
    def test_names_the_printers_its_panels_read(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        make_printer("Unused")
        voron = make_printer("Voron")
        dashboard = create(client, auth_headers, causes(printer_id=voron.id))

        body = client.get(f"{URL}/{dashboard}/export", headers=auth_headers).json()

        assert body["printers"] == [{"id": voron.id, "name": "Voron"}]

    def test_names_collections_by_path(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_collection: MakeCollection,
    ) -> None:
        jigs = make_collection("Jigs", parent=make_collection("Workshop"))
        dashboard = create(client, auth_headers, causes(collection_id=jigs.id))

        body = client.get(f"{URL}/{dashboard}/export", headers=auth_headers).json()

        assert body["collections"] == [{"id": jigs.id, "name": jigs.path}]

    def test_leaves_unnamed_a_printer_the_user_cannot_see(
        self,
        client: TestClient,
        user_headers: UserHeaders,
        make_printer: MakePrinter,
    ) -> None:
        hidden = make_printer("Secret")
        headers = user_headers()
        dashboard = create(client, headers, causes(printer_id=hidden.id))

        response = client.get(f"{URL}/{dashboard}/export", headers=headers)

        assert response.json()["printers"] == [{"id": hidden.id, "name": None}]

    def test_leaves_unnamed_a_collection_the_user_cannot_see(
        self,
        client: TestClient,
        user_headers: UserHeaders,
        make_collection: MakeCollection,
    ) -> None:
        hidden = make_collection("Secret")
        headers = user_headers()
        dashboard = create(client, headers, causes(collection_id=hidden.id))

        response = client.get(f"{URL}/{dashboard}/export", headers=headers)

        assert response.json()["collections"] == [{"id": hidden.id, "name": None}]

    def test_answers_not_found_for_another_users_dashboard(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        dashboard = create(client, user_headers("owner"), causes())

        response = client.get(
            f"{URL}/{dashboard}/export", headers=user_headers("stranger")
        )

        assert response.status_code == 404, response.text

    def test_exports_the_overview_as_a_dashboard(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        file = client.get(f"{URL}/overview/export", headers=auth_headers).json()

        made = client.post(
            IMPORT, headers=auth_headers, json={"file": file, "name": "My overview"}
        )

        assert made.status_code == 201, made.text
        assert [panel["id"] for panel in made.json()["panels"]] == [
            "summary",
            "completed",
            "causes",
            "printers",
        ]


class TestPreviewImport:
    def test_matches_a_printer_by_its_name(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        voron = make_printer("Voron")
        assert voron.id is not None
        source = voron.id + 40

        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=dashboard_file(
                causes(printer_id=source), printers=[{"id": source, "name": "Voron"}]
            ),
        ).json()

        assert body["printers"] == [
            {
                "id": source,
                "name": "Voron",
                "match": {"id": voron.id, "name": "Voron"},
            }
        ]

    def test_does_not_match_an_id_that_has_another_name_here(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        ender = make_printer("Ender")

        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=dashboard_file(
                causes(printer_id=ender.id),
                printers=[{"id": ender.id, "name": "Voron"}],
            ),
        ).json()

        assert body["printers"][0]["match"] is None

    def test_leaves_the_choice_open_between_two_printers_of_one_name(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        make_printer("Mini")
        second = make_printer("Mini")
        assert second.id is not None
        source = second.id + 40

        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=dashboard_file(
                causes(printer_id=source), printers=[{"id": source, "name": "Mini"}]
            ),
        ).json()

        assert body["printers"][0]["match"] is None

    def test_keeps_its_own_export_apart_from_a_namesake(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        make_printer("Mini")
        second = make_printer("Mini")
        dashboard = create(client, auth_headers, causes(printer_id=second.id))
        file = client.get(f"{URL}/{dashboard}/export", headers=auth_headers).json()

        body = client.post(PREVIEW, headers=auth_headers, json=file).json()

        assert body["printers"][0]["match"]["id"] == second.id

    def test_does_not_match_a_printer_the_user_cannot_see(
        self,
        client: TestClient,
        user_headers: UserHeaders,
        make_printer: MakePrinter,
    ) -> None:
        hidden = make_printer("Secret")

        body = client.post(
            PREVIEW,
            headers=user_headers(),
            json=dashboard_file(
                causes(printer_id=hidden.id),
                printers=[{"id": hidden.id, "name": "Secret"}],
            ),
        ).json()

        assert body["printers"][0]["match"] is None

    def test_matches_a_collection_by_its_path(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
        make_collection: MakeCollection,
    ) -> None:
        member = make_user()
        jigs = make_collection("Jigs")
        assert jigs.id is not None
        grant_collection_role(db_session, member, jigs, CollectionRole.VIEW)
        source = jigs.id + 40

        body = client.post(
            PREVIEW,
            headers=headers_for(member),
            json=dashboard_file(
                causes(collection_id=source),
                collections=[{"id": source, "name": jigs.path}],
            ),
        ).json()

        assert body["collections"][0]["match"] == {"id": jigs.id, "name": jigs.path}

    def test_asks_about_a_printer_the_file_does_not_name(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = client.post(
            PREVIEW, headers=auth_headers, json=dashboard_file(causes(printer_id=7))
        ).json()

        assert body["printers"] == [{"id": 7, "name": None, "match": None}]

    def test_shows_the_panels_the_file_holds(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        body = client.post(
            PREVIEW,
            headers=auth_headers,
            json=dashboard_file(causes("first", printer_id=7), causes("second")),
        ).json()

        assert [(panel["id"], panel["printer_id"]) for panel in body["panels"]] == [
            ("first", 7),
            ("second", None),
        ]

    def test_stores_nothing(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.post(PREVIEW, headers=auth_headers, json=dashboard_file(causes()))

        assert client.get(URL, headers=auth_headers).json() == []

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"format": "grafana"}, id="another format"),
            pytest.param({"version": 2}, id="a later version"),
            pytest.param({"panels": [causes(), causes()]}, id="repeated panel"),
            pytest.param(
                {"printers": [{"id": 1, "name": "A"}, {"id": 1, "name": "B"}]},
                id="printer named twice",
            ),
            pytest.param(
                {"collections": [{"id": 1, "name": "A"}, {"id": 1, "name": "B"}]},
                id="collection named twice",
            ),
            pytest.param({"script": "x"}, id="unknown field"),
        ],
    )
    def test_refuses_a_file_it_cannot_read(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        change: dict[str, Any],
    ) -> None:
        response = client.post(
            PREVIEW, headers=auth_headers, json={**dashboard_file(causes()), **change}
        )

        assert response.status_code == 422, response.text


class TestImportDashboard:
    def test_points_each_panel_at_the_chosen_printer(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
        make_printer: MakePrinter,
    ) -> None:
        member = make_user()
        first, second = make_printer("First"), make_printer("Second")
        grant_printer_role(db_session, member, first, PrinterRole.VIEW)
        grant_printer_role(db_session, member, second, PrinterRole.VIEW)

        response = client.post(
            IMPORT,
            headers=headers_for(member),
            json={
                "file": dashboard_file(
                    causes("a", printer_id=first.id), causes("b", printer_id=second.id)
                ),
                "name": "Imported",
                "printers": [
                    {"source": first.id, "target": second.id},
                    {"source": second.id, "target": first.id},
                ],
            },
        )

        assert response.status_code == 201, response.text
        assert [panel["printer_id"] for panel in response.json()["panels"]] == [
            second.id,
            first.id,
        ]

    def test_points_a_panel_at_the_chosen_collection(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_collection: MakeCollection,
    ) -> None:
        jigs = make_collection("Jigs")

        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={
                "file": dashboard_file(causes(collection_id=900)),
                "name": "Imported",
                "collections": [{"source": 900, "target": jigs.id}],
            },
        )

        assert response.json()["panels"][0]["collection_id"] == jigs.id

    def test_widens_a_panel_to_every_printer_when_asked(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={
                "file": dashboard_file(causes(printer_id=900)),
                "name": "Imported",
                "printers": [{"source": 900, "target": None}],
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["panels"][0]["printer_id"] is None

    def test_keeps_a_cost_panels_report_settings(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        panel = {
            "id": "delivery",
            "kind": "cost_report",
            "metric": "delivery",
            "scope": "global",
            "days": 12,
            "currency": "JPY",
            "timezone": "Asia/Tokyo",
            "width": 2,
        }

        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={"file": dashboard_file(panel), "name": "Imported"},
        )

        assert response.json()["panels"] == [panel]

    @pytest.mark.parametrize("subject", ["printer_id", "collection_id"])
    def test_refuses_a_subject_nobody_chose(
        self, client: TestClient, auth_headers: dict[str, str], subject: str
    ) -> None:
        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={
                "file": dashboard_file({**causes(), subject: 900}),
                "name": "Imported",
            },
        )

        assert (response.status_code, response.json()["detail"]) == (
            422,
            "dashboard_subject_not_chosen",
        )
        assert client.get(URL, headers=auth_headers).json() == []

    def test_refuses_a_printer_the_user_cannot_see(
        self,
        client: TestClient,
        user_headers: UserHeaders,
        make_printer: MakePrinter,
    ) -> None:
        hidden = make_printer("Secret")

        response = client.post(
            IMPORT,
            headers=user_headers(),
            json={
                "file": dashboard_file(causes(printer_id=900)),
                "name": "Imported",
                "printers": [{"source": 900, "target": hidden.id}],
            },
        )

        assert (response.status_code, response.json()["detail"]) == (
            422,
            "dashboard_subject_unavailable",
        )

    def test_refuses_a_collection_in_trash(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_collection: MakeCollection,
    ) -> None:
        gone = make_collection("Gone", trashed=utcnow())

        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={
                "file": dashboard_file(causes(collection_id=900)),
                "name": "Imported",
                "collections": [{"source": 900, "target": gone.id}],
            },
        )

        assert (response.status_code, response.json()["detail"]) == (
            422,
            "dashboard_subject_unavailable",
        )

    def test_refuses_two_choices_for_one_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={
                "file": dashboard_file(causes(printer_id=900)),
                "name": "Imported",
                "printers": [{"source": 900, "target": None}] * 2,
            },
        )

        assert response.status_code == 422, response.text

    def test_refuses_a_name_the_user_already_has(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        create(client, auth_headers, causes())

        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={"file": dashboard_file(causes()), "name": "Workshop"},
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "dashboard_name_exists",
        )

    def test_rejects_a_blank_name(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.post(
            IMPORT,
            headers=auth_headers,
            json={"file": dashboard_file(causes()), "name": "   "},
        )

        assert response.status_code == 422, response.text

    def test_refuses_a_read_only_token(
        self, client: TestClient, user_headers: UserHeaders
    ) -> None:
        response = client.post(
            IMPORT,
            headers=user_headers(scope="read"),
            json={"file": dashboard_file(causes()), "name": "Imported"},
        )

        assert response.json()["detail"] == "insufficient_scope"
