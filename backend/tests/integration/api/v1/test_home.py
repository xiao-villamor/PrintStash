"""Each account arranges its own Home, and a layout only says what to draw.

An account without a saved layout gets a default that leaves out what the
workshop does not have yet. A saved layout is a placement on a twelve-column
grid: widgets are a closed set, cells never overlap, and an account cannot
place a widget whose read it may not make. Reset forgets the arrangement.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import PrintJobState
from app.modules.administration.runtime_config import set_spoolman_enabled
from tests.factories.protocols import MakeUser
from tests.integration.conftest import HeadersFor, UserHeaders

URL = "/api/v1/home/layout"


def cell(widget: str, x: int, y: int, w: int, h: int) -> dict[str, Any]:
    return {"widget": widget, "x": x, "y": y, "w": w, "h": h}


def widgets(body: dict[str, Any]) -> list[str]:
    return [placement["widget"] for placement in body["widgets"]]


class TestReadLayout:
    def test_requires_an_account(self, client: TestClient):
        assert client.get(URL).status_code == 401

    def test_a_new_workshop_opens_on_its_library(
        self, client: TestClient, auth_headers: dict[str, str]
    ):
        body = client.get(URL, headers=auth_headers).json()

        assert body["customized"] is False
        assert widgets(body) == [
            "library_figures",
            "storage",
            "collections",
            "recent_models",
            "continue",
            "heaviest_models",
        ]

    def test_printers_join_the_default_once_the_workshop_has_one(
        self, client: TestClient, auth_headers: dict[str, str], make_printer
    ):
        make_printer()

        names = widgets(client.get(URL, headers=auth_headers).json())

        assert {"printers", "attention", "utilization", "printer_activity"} <= set(
            names
        )
        assert "print_month" not in names

    def test_what_needs_attention_opens_the_page(
        self, client: TestClient, auth_headers: dict[str, str], make_printer
    ):
        make_printer()

        placed = client.get(URL, headers=auth_headers).json()["widgets"]

        assert {p["widget"] for p in placed if p["y"] == 0} == {"printers", "attention"}

    def test_the_month_joins_the_default_after_a_finished_print(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_model,
        make_file,
        make_print_job,
        make_printer,
    ):
        make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=utcnow() - timedelta(days=2),
        )

        names = widgets(client.get(URL, headers=auth_headers).json())

        assert {"print_month", "most_printed"} <= set(names)

    def test_a_month_without_prints_leaves_the_month_out(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_model,
        make_file,
        make_print_job,
        make_printer,
    ):
        make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=utcnow() - timedelta(days=45),
        )

        names = widgets(client.get(URL, headers=auth_headers).json())

        assert not {"print_month", "most_printed"} & set(names)

    def test_prints_of_a_removed_printer_leave_the_month_out(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_model,
        make_file,
        make_print_job,
        make_printer,
    ):
        printer = make_printer()
        make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=utcnow() - timedelta(days=2),
        )
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        names = widgets(client.get(URL, headers=auth_headers).json())

        assert "print_month" not in names

    def test_the_column_beside_the_models_ends_with_them(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_model,
        make_file,
        make_print_job,
        make_printer,
    ):
        make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=utcnow() - timedelta(days=2),
        )
        set_spoolman_enabled(db_session, True)

        placed = {
            p["widget"]: p
            for p in client.get(URL, headers=auth_headers).json()["widgets"]
        }

        models = placed["recent_models"]
        end = models["y"] + models["h"]
        assert placed["continue"] == cell("continue", 8, models["y"], 4, 1)
        assert placed["most_printed"] == cell("most_printed", 8, models["y"] + 1, 4, 3)
        assert placed["heaviest_models"] == cell("heaviest_models", 8, end - 3, 4, 3)
        # What the column could not hold spans the row under both.
        assert placed["spools"] == cell("spools", 0, end, 12, 3)

    def test_a_member_default_leaves_out_administrator_widgets(
        self, client: TestClient, user_headers: UserHeaders
    ):
        names = widgets(client.get(URL, headers=user_headers()).json())

        assert "storage" not in names
        assert "heaviest_models" in names

    def test_a_member_may_place_ready_to_print(
        self, client: TestClient, user_headers: UserHeaders
    ):
        layout = {"widgets": [cell("ready_to_print", 0, 0, 4, 3)]}

        saved = client.put(URL, headers=user_headers(), json=layout)

        assert (saved.status_code, widgets(saved.json())) == (200, ["ready_to_print"])

    def test_default_cells_do_not_overlap(
        self, client: TestClient, auth_headers: dict[str, str], make_printer
    ):
        make_printer()
        placed = client.get(URL, headers=auth_headers).json()["widgets"]

        cells = {
            (x, y)
            for p in placed
            for x in range(p["x"], p["x"] + p["w"])
            for y in range(p["y"], p["y"] + p["h"])
        }
        assert len(cells) == sum(p["w"] * p["h"] for p in placed)


class TestSaveLayout:
    def test_returns_the_saved_arrangement_on_the_next_read(
        self, client: TestClient, auth_headers: dict[str, str]
    ):
        layout = [cell("storage", 0, 0, 6, 4), cell("recent_models", 6, 0, 6, 8)]

        saved = client.put(URL, headers=auth_headers, json={"widgets": layout})

        assert saved.status_code == 200
        assert client.get(URL, headers=auth_headers).json() == {
            "widgets": layout,
            "customized": True,
        }

    def test_keeps_an_empty_home(self, client: TestClient, auth_headers):
        client.put(URL, headers=auth_headers, json={"widgets": []})

        assert client.get(URL, headers=auth_headers).json() == {
            "widgets": [],
            "customized": True,
        }

    @pytest.mark.parametrize(
        "layout",
        [
            pytest.param(
                [cell("storage", 0, 0, 4, 3), cell("inbox", 3, 2, 4, 3)], id="overlap"
            ),
            pytest.param(
                [cell("inbox", 0, 0, 4, 3), cell("inbox", 4, 0, 4, 3)], id="twice"
            ),
            pytest.param([cell("inbox", 10, 0, 4, 3)], id="past-last-column"),
            pytest.param([cell("printers", 0, 0, 5, 3)], id="below-minimum-width"),
            pytest.param([cell("recent_models", 0, 0, 8, 3)], id="below-minimum-rows"),
            pytest.param([cell("weather", 0, 0, 4, 3)], id="unknown-widget"),
        ],
    )
    def test_refuses_a_layout_it_could_not_draw(
        self, client: TestClient, auth_headers: dict[str, str], layout
    ):
        response = client.put(URL, headers=auth_headers, json={"widgets": layout})

        assert response.status_code == 422
        assert client.get(URL, headers=auth_headers).json()["customized"] is False

    @pytest.mark.parametrize("widget", ["storage", "system_load"])
    def test_refuses_an_administrator_widget_from_a_member(
        self, client: TestClient, user_headers: UserHeaders, widget: str
    ):
        headers = user_headers()

        response = client.put(
            URL, headers=headers, json={"widgets": [cell(widget, 0, 0, 4, 3)]}
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "home_widget_unavailable"

    def test_lets_a_member_place_the_clock(
        self, client: TestClient, user_headers: UserHeaders
    ):
        headers = user_headers()
        layout = [cell("clock", 0, 0, 2, 2)]

        response = client.put(URL, headers=headers, json={"widgets": layout})

        assert response.status_code == 200, response.text
        assert response.json()["widgets"] == layout

    def test_requires_write_access(self, client: TestClient, user_headers: UserHeaders):
        headers = user_headers(scope="read")

        response = client.put(URL, headers=headers, json={"widgets": []})

        assert response.status_code in {401, 403}

    def test_leaves_other_accounts_on_their_own_layout(
        self, client: TestClient, auth_headers: dict[str, str], user_headers
    ):
        member = user_headers()
        client.put(URL, headers=member, json={"widgets": [cell("inbox", 0, 0, 4, 3)]})

        assert client.get(URL, headers=auth_headers).json()["customized"] is False


def layout_file(*cells: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {
        "format": "printstash.home-layout",
        "version": 1,
        "widgets": list(cells),
        **fields,
    }


class TestLayoutFileAccess:
    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", f"{URL}/export"), ("POST", f"{URL}/preview")],
    )
    def test_requires_a_signed_in_user(
        self, client: TestClient, method: str, path: str
    ):
        assert client.request(method, path).status_code == 401


class TestExportLayout:
    def test_returns_a_file_the_same_account_can_open(
        self, client: TestClient, auth_headers: dict[str, str]
    ):
        layout = [cell("storage", 0, 0, 4, 3), cell("inbox", 4, 0, 4, 3)]
        client.put(URL, headers=auth_headers, json={"widgets": layout})

        file = client.get(f"{URL}/export", headers=auth_headers).json()
        preview = client.post(f"{URL}/preview", headers=auth_headers, json=file)

        assert preview.json() == {"widgets": layout, "unavailable": []}


class TestPreviewLayout:
    def test_leaves_out_administrator_widgets_for_a_member(
        self, client: TestClient, user_headers: UserHeaders
    ):
        inbox = cell("inbox", 4, 0, 4, 3)

        body = client.post(
            f"{URL}/preview",
            headers=user_headers(),
            json=layout_file(cell("storage", 0, 0, 4, 3), inbox),
        ).json()

        assert body == {"widgets": [inbox], "unavailable": ["storage"]}

    def test_saves_nothing(self, client: TestClient, auth_headers: dict[str, str]):
        client.post(
            f"{URL}/preview",
            headers=auth_headers,
            json=layout_file(cell("inbox", 0, 0, 4, 3)),
        )

        assert client.get(URL, headers=auth_headers).json()["customized"] is False

    @pytest.mark.parametrize(
        "file",
        [
            pytest.param(layout_file(format="printstash.other"), id="another format"),
            pytest.param(layout_file(version=2), id="a later version"),
            pytest.param(
                layout_file(cell("inbox", 0, 0, 4, 3), cell("clock", 0, 0, 3, 2)),
                id="overlapping widgets",
            ),
        ],
    )
    def test_refuses_a_file_it_cannot_draw(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        file: dict[str, Any],
    ):
        response = client.post(f"{URL}/preview", headers=auth_headers, json=file)

        assert response.status_code == 422, response.text


class TestResetLayout:
    def test_returns_to_the_default(self, client: TestClient, auth_headers):
        client.put(URL, headers=auth_headers, json={"widgets": []})

        reset = client.delete(URL, headers=auth_headers)

        assert reset.status_code == 200
        assert reset.json()["customized"] is False
        assert "recent_models" in widgets(reset.json())


class TestLostAccess:
    def test_drops_a_saved_administrator_widget_after_demotion(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ):
        admin = make_user(superuser=True)
        layout = [cell("storage", 0, 0, 4, 3), cell("inbox", 4, 0, 4, 3)]
        client.put(URL, headers=headers_for(admin), json={"widgets": layout})
        admin.is_superuser = False
        db_session.add(admin)
        db_session.commit()

        body = client.get(URL, headers=headers_for(admin)).json()

        assert widgets(body) == ["inbox"]
