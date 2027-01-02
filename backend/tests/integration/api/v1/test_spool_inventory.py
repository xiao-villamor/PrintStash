"""The filament inventory PrintStash keeps itself, as its HTTP clients see it.

If this goes red, an operator without Spoolman can lose track of a roll: a
weight changes without a movement explaining it, a repeated request counts
twice, a stale tab overwrites a newer weighing, or two inventories are active.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import (
    LocalSpool,
    LocalSpoolMovement,
    PrinterMaterialSlot,
    PrintJobState,
    SpoolMovementKind,
    SystemConfig,
)
from app.modules.printing import print_spools, spoolman_editing
from app.modules.work import events
from tests._statements import StatementLog
from tests.factories.protocols import (
    HeadersFor,
    MakeLocalSpool,
    MakeSystemConfig,
    MakeUser,
)

INVENTORY = "/api/v1/inventory"
SPOOLS = f"{INVENTORY}/spools"
FIRST_OPERATION = "00000000-0000-4000-8000-000000000001"
SECOND_OPERATION = "00000000-0000-4000-8000-000000000002"
DRAFT: dict[str, Any] = {
    "operation_id": FIRST_OPERATION,
    "name": "Workshop PLA",
    "material": "PLA",
    "color_hex": "FF6A13",
    "vendor": "Example Filaments",
    "location": "Shelf A",
    "tare_g": 200,
    "initial_g": 1000,
    "remaining_g": 1000,
}
WEIGHING: dict[str, Any] = {
    "revision": 1,
    "operation_id": SECOND_OPERATION,
    "kind": "net",
    "grams": 625,
    "reason": "After a print",
}
SPOOLMAN_URL = "http://spoolman.local:7912"


def _balances(client: TestClient, headers: dict[str, str], spool_id: int | None):
    response = client.get(f"{SPOOLS}/{spool_id}/history", headers=headers)
    assert response.status_code == 200, response.text
    return [(row["kind"], row["delta_g"], row["balance_g"]) for row in response.json()]


class TestReadInventory:
    def test_starts_unconfigured(self, client: TestClient, auth_headers) -> None:
        response = client.get(INVENTORY, headers=auth_headers)

        assert response.json() == {"source": "unconfigured", "spools": []}

    def test_lists_every_field_of_a_roll(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool(
            "Ocean", remaining_g=350, color_hex="0A84FF", tare_mg=200_500
        )

        response = client.get(INVENTORY, headers=auth_headers)

        assert response.json() == {
            "source": "local",
            "spools": [
                {
                    "id": spool.id,
                    "label_ref": response.json()["spools"][0]["label_ref"],
                    "specifications": None,
                    "remaining_m": None,
                    "in_progress_g": None,
                    "revision": 1,
                    "name": "Ocean",
                    "material": "PLA",
                    "color_hex": "0A84FF",
                    "vendor": None,
                    "location": None,
                    "tare_g": 200.5,
                    "initial_g": 1000,
                    "remaining_g": 350,
                    "archived": False,
                }
            ],
        }

    def test_labels_distinguish_identical_rolls_after_a_rename(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        first = make_local_spool("PLA")
        make_local_spool("PLA")
        rolls = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        renamed = client.patch(
            f"{SPOOLS}/{first.id}",
            headers=auth_headers,
            json={"revision": 1, "name": "Blue"},
        )
        assert rolls[0]["label_ref"] != rolls[1]["label_ref"]
        assert renamed.json()["label_ref"] == rolls[0]["label_ref"]

    def test_lists_archived_rolls_after_the_others(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        make_local_spool("A finished roll", archived=True)
        make_local_spool("Roll in use")

        spools = client.get(INVENTORY, headers=auth_headers).json()["spools"]

        assert [spool["name"] for spool in spools] == ["Roll in use", "A finished roll"]

    @pytest.mark.parametrize(
        "configured",
        [
            pytest.param(
                {"spoolman_enabled": True, "spoolman_base_url": SPOOLMAN_URL},
                id="connected",
            ),
            pytest.param({"spoolman_base_url": SPOOLMAN_URL}, id="switched-off"),
            pytest.param({"spoolman_enabled": True}, id="without-address"),
        ],
    )
    def test_keeps_an_existing_spoolman_as_the_source(
        self,
        client: TestClient,
        auth_headers,
        make_system_config: MakeSystemConfig,
        configured: dict[str, Any],
    ) -> None:
        make_system_config(**configured)

        response = client.get(INVENTORY, headers=auth_headers)

        assert response.json() == {"source": "spoolman", "spools": []}

    @pytest.mark.parametrize("history", [False, True], ids=["stock", "history"])
    def test_refuses_a_member_read(
        self,
        client: TestClient,
        user_headers,
        make_local_spool: MakeLocalSpool,
        history: bool,
    ) -> None:
        spool = make_local_spool("Shared roll")
        path = f"{SPOOLS}/{spool.id}/history" if history else INVENTORY

        response = client.get(path, headers=user_headers(scope="read"))

        assert response.status_code == 403

    def test_reads_many_rolls_with_the_same_statements(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        sql_statements: StatementLog,
    ) -> None:
        make_local_spool()
        with sql_statements.recording():
            client.get(INVENTORY, headers=auth_headers)
        with_one = sql_statements.count
        for _ in range(10):
            make_local_spool()

        with sql_statements.recording():
            client.get(INVENTORY, headers=auth_headers)

        assert sql_statements.count == with_one

    def test_requires_a_signed_in_user(self, client: TestClient) -> None:
        assert client.get(INVENTORY).status_code == 401


class TestCreateSpool:
    def test_returns_the_registered_roll(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        assert response.status_code == 201, response.text
        created = response.json()
        described = {key: DRAFT[key] for key in DRAFT if key != "operation_id"}
        assert created == described | {
            "id": created["id"],
            "label_ref": created["label_ref"],
            "specifications": None,
            "remaining_m": None,
            "in_progress_g": None,
            "revision": 1,
            "archived": False,
        }

    def test_activates_the_local_inventory(
        self, client: TestClient, auth_headers
    ) -> None:
        client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        response = client.get(INVENTORY, headers=auth_headers)

        assert response.json()["source"] == "local"

    def test_opens_a_partly_used_roll_at_its_remaining_weight(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.post(
            SPOOLS, headers=auth_headers, json=DRAFT | {"remaining_g": 350.125}
        )

        assert _balances(client, auth_headers, response.json()["id"]) == [
            ("opening", 350.125, 350.125)
        ]

    def test_accepts_an_empty_roll(self, client: TestClient, auth_headers) -> None:
        response = client.post(
            SPOOLS, headers=auth_headers, json=DRAFT | {"remaining_g": 0}
        )

        assert response.status_code == 201, response.text
        assert response.json()["remaining_g"] == 0

    def test_repeating_the_request_returns_the_same_roll(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        first = client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        repeated = client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        assert repeated.json() == first.json()
        assert len(db_session.exec(select(LocalSpool)).all()) == 1

    def test_refuses_an_operation_id_used_for_another_roll(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        response = client.post(
            SPOOLS, headers=auth_headers, json=DRAFT | {"name": "Another roll"}
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "spool_operation_reused"
        assert len(db_session.exec(select(LocalSpool)).all()) == 1

    def test_refuses_a_roll_while_spoolman_is_configured(
        self,
        client: TestClient,
        auth_headers,
        make_system_config: MakeSystemConfig,
        db_session: Session,
    ) -> None:
        make_system_config(spoolman_base_url=SPOOLMAN_URL)

        response = client.post(SPOOLS, headers=auth_headers, json=DRAFT)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "spoolman_inventory_active"
        assert db_session.exec(select(LocalSpool)).all() == []

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"name": "  "}, id="blank-name"),
            pytest.param({"name": "a\x00b"}, id="control-character"),
            pytest.param({"name": "a" * 201}, id="long-name"),
            pytest.param({"material": None}, id="no-material"),
            pytest.param({"color_hex": "#FF6A1"}, id="colour-with-hash"),
            pytest.param({"initial_g": 0}, id="zero-starting-weight"),
            pytest.param({"remaining_g": -1}, id="negative-remaining"),
            pytest.param({"remaining_g": 1000.001}, id="remaining-over-starting"),
            pytest.param({"remaining_g": 1.0001}, id="finer-than-a-milligram"),
            pytest.param({"initial_g": 1_000_001}, id="over-a-tonne"),
            pytest.param({"tare_g": -1}, id="negative-tare"),
            pytest.param({"operation_id": "again"}, id="operation-not-a-uuid"),
            pytest.param({"revision": 1}, id="unknown-field"),
        ],
    )
    def test_refuses_an_invalid_roll(
        self, client: TestClient, auth_headers, change: dict[str, Any]
    ) -> None:
        response = client.post(SPOOLS, headers=auth_headers, json=DRAFT | change)

        assert response.status_code == 422, response.text

    def test_refuses_a_user_who_is_not_an_administrator(
        self, client: TestClient, user_headers, db_session: Session
    ) -> None:
        response = client.post(SPOOLS, headers=user_headers(scope="write"), json=DRAFT)

        assert response.status_code == 403, response.text
        assert db_session.exec(select(LocalSpool)).all() == []

    def test_refuses_an_administrator_with_a_read_token(
        self, client: TestClient, make_user: MakeUser, headers_for: HeadersFor
    ) -> None:
        reader = headers_for(make_user(superuser=True), scope="read")

        response = client.post(SPOOLS, headers=reader, json=DRAFT)

        assert response.status_code == 401, response.text


class TestUpdateSpool:
    def test_tag_assignment_is_exclusive_until_explicitly_removed(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ):
        first = make_local_spool("First")
        second = make_local_spool("Second")
        tag = "04aabbcc112233"

        def change(spool, revision, uid):
            return client.patch(
                f"{SPOOLS}/{spool.id}",
                headers=auth_headers,
                json={"revision": revision, "nfc_uid": uid},
            )

        assert change(first, 1, "not-a-tag").status_code == 422
        linked = change(first, 1, tag.upper())
        assert linked.status_code == 200, linked.text
        assert linked.json()["nfc_uid"] == tag
        assert change(second, 1, tag).status_code == 409
        assert change(first, 1, None).status_code == 409
        assert change(second, 1, tag).status_code == 409
        assert "nfc_uid" not in change(first, 2, None).json()
        assert change(second, 1, tag).status_code == 200
        rolls = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert [(roll["name"], roll.get("nfc_uid")) for roll in rolls] == [
            ("First", None),
            ("Second", tag),
        ]
        assert _balances(client, auth_headers, first.id) == [("opening", 1000, 1000)]

    def test_saves_the_edited_description(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool("Roll", vendor="Old", tare_mg=100_000)
        edits = {
            "name": "Ocean",
            "material": "PETG",
            "color_hex": "0A84FF",
            "vendor": None,
            "location": "Shelf B",
            "tare_g": 201.5,
        }

        response = client.patch(
            f"{SPOOLS}/{spool.id}", headers=auth_headers, json={"revision": 1, **edits}
        )

        assert response.status_code == 200, response.text
        saved = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert saved == [
            edits
            | {
                "id": spool.id,
                "revision": 2,
                "label_ref": response.json()["label_ref"],
                "specifications": None,
                "remaining_m": None,
                "in_progress_g": None,
                "initial_g": 1000,
                "remaining_g": 1000,
                "archived": False,
            }
        ]

    @pytest.mark.parametrize(
        "archived", [pytest.param(True, id="archive"), pytest.param(False, id="return")]
    )
    def test_changes_whether_a_roll_is_archived(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        archived: bool,
    ) -> None:
        spool = make_local_spool(archived=not archived)

        response = client.patch(
            f"{SPOOLS}/{spool.id}",
            headers=auth_headers,
            json={"revision": 1, "archived": archived},
        )

        assert response.json()["archived"] is archived, response.text

    def test_keeps_the_history_of_an_archived_roll(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool(remaining_g=40)

        client.patch(
            f"{SPOOLS}/{spool.id}",
            headers=auth_headers,
            json={"revision": 1, "archived": True},
        )

        assert _balances(client, auth_headers, spool.id) == [("opening", 40, 40)]

    def test_keeps_the_revision_when_nothing_changes(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool("Ocean")

        response = client.patch(
            f"{SPOOLS}/{spool.id}",
            headers=auth_headers,
            json={"revision": 1, "name": "Ocean"},
        )

        assert response.json()["revision"] == 1, response.text

    def test_refuses_a_stale_edit(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool("Ocean", revision=2)

        response = client.patch(
            f"{SPOOLS}/{spool.id}",
            headers=auth_headers,
            json={"revision": 1, "name": "Overwritten"},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "spool_changed"
        saved = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert saved[0]["name"] == "Ocean"

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({}, id="no-change"),
            pytest.param({"name": None}, id="null-name"),
            pytest.param({"material": None}, id="null-material"),
            pytest.param({"archived": None}, id="null-archived"),
            pytest.param({"remaining_g": 10}, id="remaining-weight"),
            pytest.param({"initial_g": 10}, id="starting-weight"),
        ],
    )
    def test_refuses_an_invalid_edit(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        change: dict[str, Any],
    ) -> None:
        spool = make_local_spool()

        response = client.patch(
            f"{SPOOLS}/{spool.id}", headers=auth_headers, json={"revision": 1} | change
        )

        assert response.status_code == 422, response.text

    def test_reports_a_missing_roll(self, client: TestClient, auth_headers) -> None:
        response = client.patch(
            f"{SPOOLS}/404", headers=auth_headers, json={"revision": 1, "name": "Roll"}
        )

        assert response.status_code == 404, response.text

    def test_refuses_a_user_who_is_not_an_administrator(
        self, client: TestClient, user_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool()

        response = client.patch(
            f"{SPOOLS}/{spool.id}",
            headers=user_headers(scope="write"),
            json={"revision": 1, "name": "Roll"},
        )

        assert response.status_code == 403, response.text


class TestWeighSpool:
    @pytest.mark.parametrize(
        ("kind", "grams", "delta", "balance"),
        [
            pytest.param("gross", 825, -375, 625, id="gross"),
            pytest.param("gross", 200, -1000, 0, id="gross-equal-to-tare"),
            pytest.param("net", 625.125, -374.875, 625.125, id="net"),
            pytest.param("net", 1012, 12, 1012, id="net-over-starting-weight"),
            pytest.param("net", 1000, 0, 1000, id="net-unchanged"),
            pytest.param("adjust", -42, -42, 958, id="adjust-down"),
            pytest.param("adjust", -1000, -1000, 0, id="adjust-to-zero"),
            pytest.param("adjust", 0.001, 0.001, 1000.001, id="adjust-up"),
        ],
    )
    def test_records_the_balance_with_its_movement(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        kind: str,
        grams: float,
        delta: float,
        balance: float,
    ) -> None:
        spool = make_local_spool(tare_mg=200_000)

        response = client.post(
            f"{SPOOLS}/{spool.id}/weigh",
            headers=auth_headers,
            json=WEIGHING | {"kind": kind, "grams": grams},
        )

        assert response.status_code == 200, response.text
        weighed = response.json()
        assert (weighed["remaining_g"], weighed["revision"]) == (balance, 2)
        assert _balances(client, auth_headers, spool.id)[0] == (kind, delta, balance)

    def test_repeating_the_request_counts_once(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        url = f"{SPOOLS}/{make_local_spool().id}"
        adjustment = WEIGHING | {"kind": "adjust", "grams": -42}
        client.post(f"{url}/weigh", headers=auth_headers, json=adjustment)

        repeated = client.post(f"{url}/weigh", headers=auth_headers, json=adjustment)

        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["remaining_g"] == 958
        history = client.get(f"{url}/history", headers=auth_headers).json()
        assert len(history) == 2

    def test_refuses_an_operation_id_used_for_another_weighing(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        url = f"{SPOOLS}/{make_local_spool().id}/weigh"
        client.post(url, headers=auth_headers, json=WEIGHING)

        response = client.post(url, headers=auth_headers, json=WEIGHING | {"grams": 1})

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "spool_operation_reused"

    def test_refuses_an_operation_id_used_for_another_roll(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        weighed, other = make_local_spool(), make_local_spool()
        client.post(f"{SPOOLS}/{weighed.id}/weigh", headers=auth_headers, json=WEIGHING)

        response = client.post(
            f"{SPOOLS}/{other.id}/weigh", headers=auth_headers, json=WEIGHING
        )

        assert response.status_code == 409, response.text
        assert _balances(client, auth_headers, other.id) == [("opening", 1000, 1000)]

    @pytest.mark.parametrize(
        ("roll", "weighing", "status", "detail"),
        [
            pytest.param({"revision": 2}, {}, 409, "spool_changed", id="stale"),
            pytest.param({"archived": True}, {}, 409, "spool_archived", id="archived"),
            pytest.param(
                {"tare_mg": None},
                {"kind": "gross", "grams": 825},
                422,
                "spool_tare_unknown",
                id="gross-without-tare",
            ),
            pytest.param(
                {"tare_mg": 200_000},
                {"kind": "gross", "grams": 199.999},
                422,
                "spool_gross_below_tare",
                id="gross-below-tare",
            ),
            pytest.param(
                {},
                {"kind": "adjust", "grams": -1000.001},
                422,
                "spool_balance_negative",
                id="below-zero",
            ),
            pytest.param(
                {},
                {"kind": "adjust", "grams": 1_000_000},
                422,
                "spool_balance_too_large",
                id="over-a-tonne",
            ),
        ],
    )
    def test_keeps_the_balance_when_it_refuses(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        roll: dict[str, Any],
        weighing: dict[str, Any],
        status: int,
        detail: str,
    ) -> None:
        spool = make_local_spool(**roll)

        response = client.post(
            f"{SPOOLS}/{spool.id}/weigh",
            headers=auth_headers,
            json=WEIGHING | weighing,
        )

        assert (response.status_code, response.json()["detail"]) == (status, detail)
        assert _balances(client, auth_headers, spool.id) == [("opening", 1000, 1000)]

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"kind": "opening"}, id="opening"),
            pytest.param({"kind": "adjust", "grams": 0}, id="adjust-by-nothing"),
            pytest.param({"grams": -1}, id="negative-net"),
            pytest.param({"kind": "gross", "grams": -1}, id="negative-gross"),
            pytest.param({"grams": 1.0001}, id="finer-than-a-milligram"),
            pytest.param({"reason": " "}, id="blank-reason"),
        ],
    )
    def test_refuses_an_invalid_weighing(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        change: dict[str, Any],
    ) -> None:
        response = client.post(
            f"{SPOOLS}/{make_local_spool().id}/weigh",
            headers=auth_headers,
            json=WEIGHING | change,
        )

        assert response.status_code == 422, response.text

    def test_reports_a_missing_roll(self, client: TestClient, auth_headers) -> None:
        response = client.post(
            f"{SPOOLS}/404/weigh", headers=auth_headers, json=WEIGHING
        )

        assert response.status_code == 404, response.text

    def test_refuses_a_user_who_is_not_an_administrator(
        self, client: TestClient, user_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        response = client.post(
            f"{SPOOLS}/{make_local_spool().id}/weigh",
            headers=user_headers(scope="write"),
            json=WEIGHING,
        )

        assert response.status_code == 403, response.text


class TestReadSpoolHistory:
    def test_explains_the_newest_change_first(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        url = f"{SPOOLS}/{make_local_spool().id}"
        client.post(f"{url}/weigh", headers=auth_headers, json=WEIGHING)

        history = client.get(f"{url}/history", headers=auth_headers).json()

        assert [row["reason"] for row in history] == [
            "After a print",
            "Opening balance",
        ]

    def test_continues_below_an_already_read_movement(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        url = f"{SPOOLS}/{make_local_spool().id}"
        client.post(f"{url}/weigh", headers=auth_headers, json=WEIGHING)
        newest = client.get(f"{url}/history?limit=1", headers=auth_headers).json()

        older = client.get(
            f"{url}/history?limit=1&before={newest[0]['id']}", headers=auth_headers
        ).json()

        assert [row["kind"] for row in newest + older] == ["net", "opening"]

    def test_leaves_out_the_movements_of_other_rolls(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        spool = make_local_spool(remaining_g=100)
        make_local_spool(remaining_g=50)

        assert _balances(client, auth_headers, spool.id) == [("opening", 100, 100)]

    def test_records_who_weighed_the_roll(
        self,
        client: TestClient,
        db_session: Session,
        make_local_spool: MakeLocalSpool,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ) -> None:
        admin = make_user(superuser=True)
        client.post(
            f"{SPOOLS}/{make_local_spool().id}/weigh",
            headers=headers_for(admin, scope="admin"),
            json=WEIGHING,
        )

        movement = db_session.exec(
            select(LocalSpoolMovement).where(
                LocalSpoolMovement.kind == SpoolMovementKind.NET
            )
        ).one()

        assert movement.actor_id == admin.id

    def test_reports_a_missing_roll(self, client: TestClient, auth_headers) -> None:
        response = client.get(f"{SPOOLS}/404/history", headers=auth_headers)

        assert response.status_code == 404, response.text

    def test_requires_a_signed_in_user(
        self, client: TestClient, make_local_spool: MakeLocalSpool
    ) -> None:
        response = client.get(f"{SPOOLS}/{make_local_spool().id}/history")

        assert response.status_code == 401


class TestSpoolmanBesideLocalRolls:
    @pytest.mark.parametrize(
        "settings",
        [
            pytest.param({"enabled": True}, id="enable"),
            pytest.param({"base_url": SPOOLMAN_URL}, id="address"),
            pytest.param({"api_key": "fake-key"}, id="key"),
            pytest.param({"write_enabled": True}, id="writes"),
        ],
    )
    def test_refuses_to_connect_spoolman(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        db_session: Session,
        settings: dict[str, Any],
    ) -> None:
        make_local_spool()

        response = client.put("/api/v1/spoolman", headers=auth_headers, json=settings)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "local_inventory_active"
        db_session.expire_all()
        config = db_session.get_one(SystemConfig, 1)
        assert (
            config.spoolman_enabled,
            config.spoolman_base_url,
            config.spoolman_api_key,
            config.spoolman_write_enabled,
        ) == (False, None, None, False)

    def test_accepts_settings_that_leave_spoolman_off(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ) -> None:
        make_local_spool()

        response = client.put(
            "/api/v1/spoolman",
            headers=auth_headers,
            json={"enabled": False, "base_url": "", "write_enabled": False},
        )

        assert response.status_code == 200, response.text


class TestSpoolSpecifications:
    def test_derives_length_from_the_saved_physical_properties(
        self, client: TestClient, auth_headers
    ):
        specs = {
            "diameter_mm": 2,
            "density_g_cm3": 1.25,
            "price": 24,
            "lot": "F-12",
            "purchased_on": "2026-04-20",
            "extra": {
                "Finish": "Satin",
                "Dry": "false",
                "Temp": "65.5",
                "Due": "2028-02-29",
            },
            "extra_types": {"Dry": "boolean", "Temp": "number", "Due": "date"},
        }
        response = client.post(
            SPOOLS, headers=auth_headers, json={**DRAFT, "specifications": specs}
        )
        assert response.status_code == 201, response.text
        spool = response.json()
        assert spool["remaining_m"] == 254.648
        saved = client.get(INVENTORY, headers=auth_headers).json()["spools"][0]
        assert {key: saved["specifications"][key] for key in specs} == specs
        compatible = client.get(f"/api/v1/spool/{spool['id']}", headers=auth_headers)
        assert compatible.json()["extra"] == {
            "Finish": '"Satin"',
            "Dry": "false",
            "Temp": "65.5",
            "Due": '"2028-02-29"',
        }
        unchanged = client.patch(
            f"{SPOOLS}/{spool['id']}",
            headers=auth_headers,
            json={"revision": 1, "specifications": specs},
        )
        assert unchanged.json()["revision"] == 1
        updated = client.patch(
            f"{SPOOLS}/{spool['id']}",
            headers=auth_headers,
            json={"revision": 1, "specifications": None},
        )
        assert updated.json()["remaining_m"] is None

    @pytest.mark.parametrize(
        "specs",
        [
            {"density_g_cm3": 0},
            {"price": -1},
            {"diameter_mm": 0},
            {"extra": {"": "invalid"}},
            {"extra": {"Finish": "Satin", " Finish ": "Matte"}},
            {"extra_types": {"Dry": "boolean"}},
            {"extra": {"Dry": "yes"}, "extra_types": {"Dry": "boolean"}},
            {"extra": {"X": "1"}, "extra_types": {"X": "number", " X ": "date"}},
            {"extra": {"X": "1e999"}, "extra_types": {"X": "number"}},
            {"extra": {"X": "NaN"}, "extra_types": {"X": "number"}},
            {"extra": {"X": "01"}, "extra_types": {"X": "number"}},
            {"extra": {"X": "2026-02-29"}, "extra_types": {"X": "date"}},
            {"opened_on": "yesterday"},
        ],
    )
    def test_refuses_invalid_properties(self, client: TestClient, auth_headers, specs):
        response = client.post(
            SPOOLS, headers=auth_headers, json={**DRAFT, "specifications": specs}
        )
        assert response.status_code == 422


class TestProductDatabase:
    def test_search_does_not_activate_inventory(self, client: TestClient, auth_headers):
        response = client.get(
            f"{INVENTORY}/catalog",
            params={"q": "black PRUSAMENT galaxy pla 1000g"},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert {item["material"] for item in response.json()["products"]} == {"PLA"}
        product = next(
            item
            for item in response.json()["products"]
            if item["id"] == "prusament_pla_prusagalaxyblack_1000_175_p"
        )
        assert product["colors"] == ["3D3E3C"]
        assert product["initial_g"] == 1000
        assert product["tare_g"] == 193
        assert product["diameter_mm"] == 1.75
        assert product["density_g_cm3"] == 1.24
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "unconfigured",
            "spools": [],
        }

    def test_browse_pages_are_disjoint(self, client: TestClient, auth_headers):
        pages = [
            client.get(
                f"{INVENTORY}/catalog",
                params={"offset": offset, "limit": 5},
                headers=auth_headers,
            ).json()
            for offset in (0, 5)
        ]
        assert pages[0]["total"] == pages[1]["total"] >= 10000
        assert (
            len({product["id"] for page in pages for product in page["products"]}) == 10
        )
        missing = client.get(
            f"{INVENTORY}/catalog?q=missing-product-xy", headers=auth_headers
        )
        assert missing.json() == {"total": 0, "products": []}

    def test_only_administrators_can_browse(self, client: TestClient, user_headers):
        response = client.get(
            f"{INVENTORY}/catalog", headers=user_headers(scope="read")
        )
        assert response.status_code == 403


class TestSpoolmanSnapshot:
    path = f"{INVENTORY}/import/spoolman"
    item = {
        "id": 18,
        "filament": {
            "id": 7,
            "vendor": {"name": "Workshop"},
            "name": "Blue",
            "material": "PLA",
            "weight": 1000,
            "spool_weight": 170,
            "price": 25,
            "color_hex": "112233FF",
            "diameter": 1.75,
            "density": 1.24,
        },
        "initial_weight": 750,
        "spool_weight": 150,
        "remaining_weight": 230.123456,
        "used_weight": 519.876544,
        "price": 0,
        "location": "Rack 4",
        "lot_nr": "L7",
        "archived": True,
        "comment": "Last roll",
        "extra": {"finish": '"silk"', "dry": "false", "cycles": "3", "code": '"001"'},
    }

    def test_tag_hint_requires_matching_uid(self, client: TestClient, auth_headers):
        row = {
            **self.item,
            "archived": False,
            "extra": {"nfc_uid": '"04:00:01:AA:0B:FF:55"'},
        }
        malformed = {**row, "id": 19, "extra": {"nfc_uid": "04::0001aa0bff55"}}
        preview = client.post(
            self.path + "/preview", headers=auth_headers, json=[row, malformed]
        )
        assert preview.json()["tag_hints"] == 1
        client.post(self.path, headers=auth_headers, json=[row]).raise_for_status()
        [roll] = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert "nfc_uid" not in roll
        assert roll["pending_nfc_uid"] == "040001aa0bff55"
        path = f"{SPOOLS}/{roll['id']}"
        wrong = client.patch(
            path,
            headers=auth_headers,
            json={"revision": 1, "nfc_uid": "040001aa0bff56"},
        )
        assert wrong.status_code == 409
        paired = client.patch(
            path,
            headers=auth_headers,
            json={"revision": 1, "nfc_uid": roll["pending_nfc_uid"]},
        )
        assert paired.json()["nfc_uid"] == roll["pending_nfc_uid"]
        assert "pending_nfc_uid" not in paired.json()

    def test_duplicate_tag_hint_requires_discard(
        self, client: TestClient, auth_headers
    ):
        uid = "040001aa0bff55"
        rows = [
            {**self.item, "archived": False, "id": i, "extra": {"nfc_uid": uid}}
            for i in (18, 19)
        ]
        client.post(self.path, headers=auth_headers, json=rows).raise_for_status()
        a, b = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        pair = {"revision": 1, "nfc_uid": uid}
        path = f"{SPOOLS}/{a['id']}"
        assert client.patch(path, headers=auth_headers, json=pair).status_code == 409
        cleared = client.patch(
            f"{SPOOLS}/{b['id']}",
            headers=auth_headers,
            json={"revision": 1, "nfc_uid": None},
        )
        assert cleared.json()["revision"] == 2
        client.post(self.path, headers=auth_headers, json=rows).raise_for_status()
        assert (
            client.patch(path, headers=auth_headers, json=pair).json()["nfc_uid"] == uid
        )

    def test_previews_new_rolls_without_selecting_inventory(
        self, client: TestClient, auth_headers
    ):
        rows = [self.item, {**self.item, "id": 20, "archived": False}]
        preview = client.post(self.path + "/preview", headers=auth_headers, json=rows)
        assert preview.json() == {
            "new": 2,
            "archived": 1,
            "active_grams": 230.123,
            "unchanged": 0,
            "conflicts": [],
        }
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "unconfigured",
            "spools": [],
        }
        assert (
            client.post(self.path, headers=auth_headers, json=rows).status_code == 200
        )
        rows[1]["location"] = "Changed"
        preview = client.post(self.path + "/preview", headers=auth_headers, json=rows)
        assert preview.json() == {
            "new": 0,
            "archived": 0,
            "active_grams": 0,
            "unchanged": 1,
            "conflicts": [20],
        }

    def test_publishes_once_per_committed_import(
        self, client: TestClient, auth_headers, monkeypatch
    ):
        notices = []
        monkeypatch.setattr(
            events, "inventory_changed", lambda: notices.append("change")
        )
        snapshot = [self.item, {**self.item, "id": 20}]
        assert (
            client.post(self.path, headers=auth_headers, json=snapshot).status_code
            == 200
        )
        assert (
            client.post(self.path, headers=auth_headers, json=snapshot).status_code
            == 200
        )
        rejected = [{**self.item, "id": 23}, {**self.item, "location": "Changed"}]
        assert (
            client.post(self.path, headers=auth_headers, json=rejected).status_code
            == 409
        )
        assert notices == ["change"]

    def test_import_preserves_spool_overrides_on_retry(
        self, client: TestClient, auth_headers
    ):
        snapshot = [
            self.item,
            {
                **self.item,
                "id": 20,
                "initial_weight": None,
                "remaining_weight": None,
                "archived": False,
            },
        ]
        for expected in [2, 0]:
            response = client.post(self.path, headers=auth_headers, json=snapshot)
            assert response.status_code == 200, response.text
            assert response.json()["created"] == expected
        active, archived = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert active["remaining_g"] == 480.123
        assert archived["remaining_g"] == 230.123
        assert archived["initial_g"] == 750
        assert archived["tare_g"] == 150
        assert archived["archived"] is True
        assert archived["vendor"] == "Workshop"
        assert archived["color_hex"] == "112233"
        assert archived["specifications"]["price"] == 0
        assert archived["specifications"]["lot"] == "L7"
        assert archived["specifications"]["extra"] == {
            "finish": "silk",
            "dry": "false",
            "cycles": "3",
            "code": "001",
        }
        assert archived["specifications"]["extra_types"] == {
            "dry": "boolean",
            "cycles": "number",
        }
        history = client.get(
            f"{SPOOLS}/{archived['id']}/history", headers=auth_headers
        ).json()
        assert len(history) == 1
        assert history[0]["reason"] == "Spoolman #18"

    def test_replays_legacy_untyped_snapshot_without_changing_stock(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        legacy = {**self.item, "extra": {"dry": '"false"', "cycles": '"3"'}}
        typed = {**self.item, "extra": {"dry": "false", "cycles": "3"}}
        assert (
            client.post(self.path, headers=auth_headers, json=[legacy]).json()[
                "created"
            ]
            == 1
        )
        before = client.get(INVENTORY, headers=auth_headers).json()
        assert (
            client.post(self.path, headers=auth_headers, json=[typed]).status_code
            == 409
        )
        movement = db_session.exec(select(LocalSpoolMovement)).one()
        movement.request_digest = (
            "d7d09151648f95ac35137829b828f59f62853a72fc4e7ffc225ba281c3470639"
        )
        db_session.commit()
        assert (
            client.post(
                self.path + "/preview", headers=auth_headers, json=[typed]
            ).json()["unchanged"]
            == 1
        )
        assert (
            client.post(self.path, headers=auth_headers, json=[typed]).json()[
                "unchanged"
            ]
            == 1
        )
        assert client.get(INVENTORY, headers=auth_headers).json() == before

    def test_conflicting_second_row_rolls_back_first(
        self, client: TestClient, auth_headers
    ):
        assert (
            client.post(self.path, headers=auth_headers, json=[self.item]).status_code
            == 200
        )
        batch = [{**self.item, "id": 19}, {**self.item, "location": "Changed"}]
        assert (
            client.post(self.path, headers=auth_headers, json=batch).status_code == 409
        )
        assert len(client.get(INVENTORY, headers=auth_headers).json()["spools"]) == 1

    @pytest.mark.parametrize(
        "change",
        [
            {"id": 18},
            {"remaining_weight": -1},
            {"remaining_weight": 751},
            {"filament": {}},
            {"used_weight": None, "remaining_weight": None},
        ],
    )
    def test_rejects_bad_snapshot_before_activation(
        self, client: TestClient, auth_headers, change
    ):
        batch = [self.item, {**self.item, "id": 19, **change}]
        assert (
            client.post(self.path, headers=auth_headers, json=batch).status_code == 422
        )
        assert (
            client.get(INVENTORY, headers=auth_headers).json()["source"]
            == "unconfigured"
        )

    def test_requires_an_administrator(self, client: TestClient, user_headers):
        response = client.post(
            self.path, headers=user_headers(scope="write"), json=[self.item]
        )
        assert response.status_code == 403

    def test_connected_switch_rechecks_balances(
        self, client: TestClient, auth_headers, make_system_config, monkeypatch
    ):
        from app.modules.printing.spoolman import SpoolmanClient

        make_system_config(spoolman_base_url=SPOOLMAN_URL, spoolman_enabled=True)
        row = dict(self.item)

        async def inventory(self, *, include_archived):
            assert include_archived
            return [row]

        monkeypatch.setattr(SpoolmanClient, "list_spools", inventory)
        url = self.path + "/connected"

        def preview():
            return client.post(url + "/preview", headers=auth_headers).json()[
                "switch_token"
            ]

        def switch(token):
            return client.post(
                url + "/switch", headers=auth_headers, json={"preview": token}
            )

        first = preview()
        row["remaining_weight"] = 100
        assert switch(first).status_code == 409
        assert (
            client.get(INVENTORY, headers=auth_headers).json()["source"] == "spoolman"
        )
        assert switch(preview()).json()["created"] == 1
        [roll] = client.get(INVENTORY, headers=auth_headers).json()["spools"]
        assert roll["remaining_g"] == 100
        assert roll["archived"]

    def test_connected_preview_refuses_incomplete_stock(
        self, client: TestClient, auth_headers, make_system_config, monkeypatch
    ):
        from app.modules.printing.spoolman import SpoolmanClient

        make_system_config(spoolman_base_url=SPOOLMAN_URL, spoolman_enabled=True)

        async def inventory(self, *, include_archived):
            return [{"id": 1}]

        monkeypatch.setattr(SpoolmanClient, "list_spools", inventory)
        assert (
            client.post(
                self.path + "/connected/preview", headers=auth_headers
            ).status_code
            == 422
        )

    def test_switch_remaps_manual_feeds_only_after_fresh_preview(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        make_system_config,
        make_printer,
    ):
        config = make_system_config(
            spoolman_base_url=SPOOLMAN_URL,
            spoolman_enabled=True,
            spoolman_write_enabled=True,
        )
        printer = make_printer("Bench")
        slot = PrinterMaterialSlot(
            printer_id=printer.id,
            slot_key="rear",
            label="Rear",
            spool_id=18,
            spool_filament_id=7,
        )
        db_session.add(slot)
        db_session.commit()
        rows = [{**self.item, "archived": False}]

        def preview():
            return client.post(
                self.path + "/preview", headers=auth_headers, json=rows
            ).json()

        def switch(token):
            return client.post(
                self.path + "/switch",
                headers=auth_headers,
                json={"snapshot": rows, "preview": token},
            )

        first = preview()["switch_token"]
        rows[0]["remaining_weight"] = 200
        assert switch(first).status_code == 409
        fresh = preview()["switch_token"]
        slot.spool_filament_id = 8
        db_session.add(slot)
        db_session.commit()
        assert "switch_token" not in preview()
        assert switch(fresh).status_code == 409
        db_session.refresh(config)
        assert config.spoolman_enabled and config.spoolman_write_enabled
        assert not db_session.exec(select(LocalSpool)).all()
        slot.spool_filament_id = 7
        db_session.add(slot)
        db_session.commit()
        token = preview()["switch_token"]
        result = switch(token)
        assert result.status_code == 200, result.text
        assert switch(token).status_code == 409
        db_session.expire_all()
        roll = db_session.exec(select(LocalSpool)).one()
        assert roll.id != 18 and roll.remaining_mg == 200000
        assert (
            slot.spool_id == roll.id
            and slot.spool_filament_id is None
            and slot.spool_name == "Blue"
        )
        assert config.local_inventory_enabled and not config.spoolman_enabled
        assert not config.spoolman_write_enabled and config.spoolman_base_url is None

    def test_switch_holds_verified_tool_plans_for_local_review(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        make_system_config,
        make_print_job,
        make_file,
        make_model,
    ):
        from app.db.models import SpoolReservationPlan, StockReason

        make_system_config(spoolman_base_url=SPOOLMAN_URL, spoolman_enabled=True)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        assert target
        job = make_print_job(make_file(make_model(), filename="pending.gcode"))
        plan = [
            print_spools.PlannedSpool(tool, print_spools.SpoolSnapshot(key, None, 7))
            for tool, key in [(0, 18), (1, 19), (2, 18)]
        ]
        print_spools.stage_plan(
            db_session,
            job,
            plan,
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        stored = SpoolReservationPlan(
            job_id=job.id,
            identities={str(key): [7, "pla", "#112233"] for key in [18, 19]},
            compatibility_confirmation="prior",
        )
        db_session.add(stored)
        db_session.commit()
        rows = [{**self.item, "id": key, "archived": False} for key in [19, 18]]

        def preview():
            return client.post(
                self.path + "/preview", headers=auth_headers, json=rows
            ).json()

        def switch(token):
            return client.post(
                self.path + "/switch",
                headers=auth_headers,
                json={"snapshot": rows, "preview": token},
            )

        first = preview()["switch_token"]
        job.state = PrintJobState.UPLOADING
        db_session.add(job)
        db_session.commit()
        assert switch(first).status_code == 409
        assert not db_session.exec(select(LocalSpool)).all()
        job.state = PrintJobState.QUEUED
        db_session.add(job)
        db_session.commit()
        assert isinstance(self.item["filament"], dict)
        for change in ({"material": "PETG"}, {"color_hex": "00FF00"}, {"id": 8}):
            rows[0]["filament"] = {**self.item["filament"], **change}
            assert "switch_token" not in preview()
        rows[0]["filament"] = self.item["filament"]
        result = switch(preview()["switch_token"])
        assert result.status_code == 200, result.text
        db_session.expire_all()
        saved = print_spools.spools_for_jobs(db_session, [job.id])[job.id].planned
        assert [(entry.tool_index, entry.spool.spool_id) for entry in saved] == [
            (0, 2),
            (1, 1),
            (2, 2),
        ]
        assert all(entry.spool.spool_filament_id is None for entry in saved)
        assert job.spool_id is None and job.spool_selection_target.startswith(
            "local-target-"
        )
        assert stored.hold_reason == StockReason.REVIEW_REQUIRED
        assert stored.compatibility_confirmation is None
        assert stored.identities == {
            str(key): [None, "pla", "#112233"] for key in [1, 2]
        }

    def test_new_print_blocks_a_previously_previewed_switch(
        self,
        client: TestClient,
        auth_headers,
        make_system_config,
        make_print_job,
        make_file,
        make_model,
    ):
        make_system_config(spoolman_base_url=SPOOLMAN_URL)
        rows = [self.item]
        url = self.path + "/preview"
        token = client.post(url, headers=auth_headers, json=rows).json()["switch_token"]
        make_print_job(make_file(make_model(), filename="pending.gcode"))
        assert (
            "switch_token"
            not in client.post(url, headers=auth_headers, json=rows).json()
        )
        response = client.post(
            self.path + "/switch",
            headers=auth_headers,
            json={"snapshot": rows, "preview": token},
        )
        assert response.status_code == 409
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "spoolman",
            "spools": [],
        }

    def test_connected_preview_compares_live_feeds_without_reassigning_them(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        make_system_config,
        make_printer,
    ):
        make_system_config(spoolman_base_url=SPOOLMAN_URL)
        printer = make_printer("Bench")
        retired = make_printer("Old", trashed=True)
        for index, (spool, filament) in enumerate(
            [(18, 7), (19, 7), (19, 8), (19, None), (20, 7), (21, 7)]
        ):
            db_session.add(
                PrinterMaterialSlot(
                    printer_id=retired.id if index == 5 else printer.id,
                    slot_key=str(index),
                    label=f"Feed {index}",
                    spool_id=spool,
                    spool_filament_id=filament,
                )
            )
        db_session.commit()
        rows = [self.item, {**self.item, "id": 19, "archived": False}]
        preview = client.post(self.path + "/preview", headers=auth_headers, json=rows)
        assert preview.json()["feeds"] == [
            {
                "printer": "Bench",
                "slot": f"Feed {i}",
                "spool_id": spool,
                "status": status,
            }
            for i, (spool, status) in enumerate(
                [
                    (18, "archived"),
                    (19, "matched"),
                    (19, "mismatch"),
                    (19, "unverified"),
                    (20, "missing"),
                ]
            )
        ]
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "spoolman",
            "spools": [],
        }
        db_session.expire_all()
        assert sorted(db_session.exec(select(PrinterMaterialSlot.spool_id)).all()) == [
            18,
            19,
            19,
            19,
            20,
            21,
        ]

    def test_checks_active_plans_without_counting_reports_or_finished_jobs(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        make_system_config,
        make_print_job,
        make_file,
        make_model,
    ):
        make_system_config(spoolman_base_url=SPOOLMAN_URL)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        assert target
        artifact = make_file(make_model(), filename="part.gcode")
        job = make_print_job(artifact)
        print_spools.stage_plan(
            db_session,
            job,
            [
                print_spools.PlannedSpool(
                    tool, print_spools.SpoolSnapshot(spool, None, 7)
                )
                for tool, spool in [(0, 18), (1, 19)]
            ],
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        print_spools.stage_reports(
            db_session,
            {
                job.id: [
                    print_spools.ReportedSpool(
                        "spoolman", print_spools.SpoolSnapshot(99, None, None)
                    )
                ]
            },
        )
        db_session.commit()
        old = make_print_job(
            artifact,
            spool_id=18,
            spool_filament_id=7,
            spool_selection_target="previous",
        )
        legacy = make_print_job(
            artifact, state=PrintJobState.PAUSED, spool_id=18, spool_filament_id=7
        )
        make_print_job(artifact, state=PrintJobState.COMPLETED, spool_id=18)
        preview = client.post(
            self.path + "/preview",
            headers=auth_headers,
            json=[{**self.item, "archived": False}],
        )
        assert preview.json()["prints"] == [
            {"job_id": job.id, "tool_index": 0, "spool_id": 18, "status": "matched"},
            {"job_id": job.id, "tool_index": 1, "spool_id": 19, "status": "missing"},
            {
                "job_id": old.id,
                "tool_index": None,
                "spool_id": 18,
                "status": "other_inventory",
            },
            {
                "job_id": legacy.id,
                "tool_index": None,
                "spool_id": 18,
                "status": "unverified",
            },
        ]

    def test_refuses_a_connected_source(
        self, client: TestClient, auth_headers, make_system_config: MakeSystemConfig
    ):
        make_system_config(spoolman_base_url=SPOOLMAN_URL)
        response = client.post(self.path, headers=auth_headers, json=[self.item])
        assert response.status_code == 409
        assert client.get(INVENTORY, headers=auth_headers).json()["spools"] == []


class TestInventoryMetrics:
    def test_scrape_tracks_the_current_balance_only(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ):
        spool = make_local_spool(
            "Private blue",
            remaining_g=625,
            location="Private room",
            specifications={"density_g_cm3": 1.25, "diameter_mm": 2},
        )
        response = client.get(f"{INVENTORY}/metrics", headers=auth_headers)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert "Private" not in response.text
        key = f'{{spool_id="{spool.id}"}}'
        assert f"printstash_spool_remaining_grams{key} 625.0" in response.text
        assert f"printstash_spool_used_grams{key} 375.0" in response.text
        assert f"printstash_spool_in_progress_grams{key} 0.0" in response.text
        assert f"printstash_spool_remaining_meters{key} 159.155" in response.text
        assert (
            client.post(
                f"{SPOOLS}/{spool.id}/weigh",
                headers=auth_headers,
                json={**WEIGHING, "kind": "net", "grams": 0},
            ).status_code
            == 200
        )
        updated = client.get(f"{INVENTORY}/metrics", headers=auth_headers)
        assert f"printstash_spool_remaining_grams{key} 0.0" in updated.text
        assert "625.0" not in updated.text

    def test_metrics_require_admin_access(self, client: TestClient, user_headers):
        assert client.get(f"{INVENTORY}/metrics").status_code == 401
        assert (
            client.get(
                f"{INVENTORY}/metrics", headers=user_headers(scope="read")
            ).status_code
            == 403
        )


class TestManufacturers:
    path = INVENTORY + "/manufacturers"
    draft = {"name": "  Werkstatt  ", "tare_g": 145.125, "notes": "Cardboard"}

    def test_typed_fields_survive_legacy_edits_until_explicitly_cleared(
        self, client: TestClient, auth_headers
    ):
        fields = {
            "extra": {"Certified": "false", "Cycles": "4"},
            "extra_types": {"Certified": "boolean", "Cycles": "number"},
        }
        created = client.post(
            self.path,
            headers=auth_headers,
            json={**self.draft, "custom_fields": fields},
        )
        assert created.status_code == 201, created.text
        path = f"{self.path}/{created.json()['id']}"
        changes = {**self.draft, "revision": 1}
        invalid = {**fields, "extra": {"Certified": "sometimes", "Cycles": "4"}}
        assert (
            client.put(
                path, headers=auth_headers, json={**changes, "custom_fields": invalid}
            ).status_code
            == 422
        )
        assert (
            client.put(path, headers=auth_headers, json=changes).json()["custom_fields"]
            == fields
        )
        saved = client.get(INVENTORY, headers=auth_headers).json()["manufacturers"][0]
        assert saved["custom_fields"] == fields
        cleared = client.put(
            path,
            headers=auth_headers,
            json={**changes, "revision": 2, "custom_fields": None},
        )
        assert cleared.status_code == 200
        assert "custom_fields" not in cleared.json()

    def test_defaults_are_independent_of_physical_rolls(
        self, client: TestClient, auth_headers
    ):
        created = client.post(self.path, headers=auth_headers, json=self.draft)
        assert created.status_code == 201, created.text
        row = created.json()
        assert row == {
            **self.draft,
            "name": "Werkstatt",
            "id": row["id"],
            "revision": 1,
        }
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "unconfigured",
            "manufacturers": [row],
            "spools": [],
        }
        duplicate = client.post(
            self.path, headers=auth_headers, json={**self.draft, "name": "werkstatt"}
        )
        assert duplicate.status_code == 409
        roll = client.post(
            SPOOLS,
            headers=auth_headers,
            json={**DRAFT, "vendor": row["name"], "tare_g": row["tare_g"]},
        ).json()
        path = f"{self.path}/{row['id']}"
        changes = {**self.draft, "name": "New", "tare_g": 0, "revision": 1}
        updated = client.put(path, headers=auth_headers, json=changes)
        assert updated.json() == {**changes, "id": row["id"], "revision": 2}
        assert client.put(path, headers=auth_headers, json=changes).status_code == 409
        assert (
            client.delete(path + "?revision=1", headers=auth_headers).status_code == 409
        )
        assert (
            client.delete(path + "?revision=2", headers=auth_headers).status_code == 204
        )
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "local",
            "spools": [roll],
        }
        assert client.put(path, headers=auth_headers, json=changes).status_code == 404

    def test_requires_admin(self, client: TestClient, user_headers):
        response = client.post(
            self.path, headers=user_headers(scope="write"), json=self.draft
        )
        assert response.status_code == 403


class TestFieldDefinitions:
    path = INVENTORY + "/fields"

    def test_definitions_exist_before_stock(self, client: TestClient, auth_headers):
        payload = {"name": "  Dry by  ", "kind": "date"}
        created = client.post(self.path, headers=auth_headers, json=payload)
        assert created.status_code == 201, created.text
        field = created.json()
        assert field["name"] == "Dry by"
        assert client.get(INVENTORY, headers=auth_headers).json() == {
            "source": "unconfigured",
            "spools": [],
            "field_definitions": [field],
        }
        duplicate = client.post(
            self.path, headers=auth_headers, json={"name": "DRY BY", "kind": "number"}
        )
        assert duplicate.status_code == 409
        path = f"{self.path}/{field['id']}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        replacement = client.post(self.path, headers=auth_headers, json=payload)
        assert replacement.status_code == 201
        assert client.delete(path, headers=auth_headers).status_code == 404
        assert client.get(INVENTORY, headers=auth_headers).json()[
            "field_definitions"
        ] == [replacement.json()]

    def test_definitions_reject_invalid_writes(
        self,
        client: TestClient,
        auth_headers,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ):
        payload = {"name": "Lot", "kind": "text"}
        reader = headers_for(make_user(superuser=True), scope="read")
        assert client.post(self.path, headers=reader, json=payload).status_code == 401
        for invalid in [{"name": " "}, {"kind": "unknown"}, {"value": "hidden"}]:
            assert (
                client.post(
                    self.path, headers=auth_headers, json={**payload, **invalid}
                ).status_code
                == 422
            )
        assert (
            "field_definitions"
            not in client.get(INVENTORY, headers=auth_headers).json()
        )
