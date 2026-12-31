"""Access, credential hygiene and durable intent through the public metering API."""

from datetime import timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import Job, JobKind
from app.db.models.energy import EnergyCredential, EnergyHealth, EnergyWork
from app.modules.identity.auth import create_access_token
from tests.factories.identity import build_user
from tests.factories.printers import build_printer

BASE = "/api/v1/energy/connections"
CREATE = {
    "provider": "home_assistant",
    "name": "Workshop",
    "endpoint": "https://ha.invalid",
    "token": "fake-secret-for-testing",
}
SELECTION = {
    "version": 1,
    "energy_entity": "sensor.plug_energy",
    "physical_id": "outlet-1",
}


def _headers(session: Session, *, admin: bool) -> dict[str, str]:
    user = build_user(session, superuser=admin)
    session.commit()
    assert user.id is not None
    token = create_access_token(
        user.id, user.username, scope="admin" if admin else "write"
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def connection(client: TestClient, auth_headers: dict[str, str]) -> int:
    response = client.post(BASE, headers=auth_headers, json=CREATE)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def probe(client: TestClient, auth_headers: dict[str, str], connection: int) -> dict:
    response = client.post(
        f"{BASE}/{connection}/probe", headers=auth_headers, json=SELECTION
    )
    assert response.status_code == 202, response.text
    return response.json()


@pytest.fixture
def verified(db_session: Session, probe: dict) -> str:
    row = db_session.get(EnergyWork, UUID(probe["probe_id"]))
    assert row is not None
    row.health = EnergyHealth.CONNECTED
    row.result = {
        "fingerprint": "device-1",
        "sensors": [
            {
                "entity_id": "sensor.plug_energy",
                "quantity": "energy",
                "unit": "kWh",
                "observed_at": utcnow().isoformat(),
                "value": 400000,
                "verified_time": True,
            }
        ],
    }
    row.due_at = None
    printer = build_printer(db_session)
    db_session.commit()
    return f"/api/v1/printers/{printer.id}/energy-binding"


@pytest.fixture
def bound(
    client: TestClient, auth_headers: dict[str, str], verified: str, probe: dict
) -> int:
    response = client.put(
        verified,
        headers=auth_headers,
        json={"probe_id": probe["probe_id"], "previous_id": None},
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture
def viewer(db_session: Session, bound: int):
    from app.db.models import Printer, PrinterRole
    from app.db.models.energy import EnergyBinding, EnergyReading, Quantity
    from tests.factories.identity import grant_printer_role

    binding = db_session.get(EnergyBinding, bound)
    assert binding is not None
    printer = db_session.get(Printer, binding.printer_id)
    assert printer is not None
    user = build_user(db_session)
    assert user.id is not None
    grant = grant_printer_role(db_session, user, printer, PrinterRole.VIEW)
    db_session.add(
        EnergyReading(
            binding_id=bound,
            quantity=Quantity.POWER,
            observed_at=utcnow(),
            source_key="private-report",
            value=0,
            unit="W",
        )
    )
    db_session.commit()
    return grant, {
        "Authorization": f"Bearer {create_access_token(user.id, user.username, scope='read')}"
    }


class TestEnergy:
    @pytest.mark.parametrize(
        ("method", "url", "body"),
        [
            ("GET", BASE, None),
            ("POST", BASE, CREATE),
            ("GET", BASE + "/1", None),
            ("PATCH", BASE + "/1", {"name": "Hub", "version": 1}),
            ("POST", BASE + "/1/probe", SELECTION),
            (
                "GET",
                BASE + "/1/sensors?probe_id=00000000-0000-4000-8000-000000000001",
                None,
            ),
            ("POST", BASE + "/1/pause", {"version": 1}),
            ("GET", "/api/v1/printers/1/energy-binding", None),
            (
                "PUT",
                "/api/v1/printers/1/energy-binding",
                {
                    "probe_id": "00000000-0000-4000-8000-000000000001",
                    "previous_id": None,
                },
            ),
            ("DELETE", "/api/v1/printers/1/energy-binding?previous_id=1", None),
        ],
    )
    def test_refuses_operator_configuration(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        url: str,
        body: dict | None,
    ) -> None:
        assert client.request(method, url, json=body).status_code == 401
        response = client.request(
            method, url, headers=_headers(db_session, admin=False), json=body
        )
        assert response.status_code == 403

    @pytest.mark.parametrize(
        "change",
        [
            {"name": ""},
            {"token": "enc:v1:fake-secret-for-testing"},
            {"endpoint": "http://ha.invalid"},
            {"endpoint": "https://ha.invalid/api/services"},
            {"endpoint": "https://user:fake-secret-for-testing@ha.invalid"},
        ],
    )
    def test_redacts_invalid_input(
        self, client: TestClient, auth_headers: dict[str, str], change: dict[str, str]
    ) -> None:
        response = client.post(BASE, headers=auth_headers, json=CREATE | change)
        assert response.status_code == 422
        assert CREATE["token"] not in response.text

    def test_protects_metadata(
        self, client: TestClient, auth_headers: dict[str, str], connection: int
    ) -> None:
        response = client.get(BASE, headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["items"][0]["id"] == connection
        assert CREATE["token"] not in response.text
        assert CREATE["endpoint"] not in response.text

    def test_cannot_forward_existing_token(
        self, client: TestClient, auth_headers: dict[str, str], connection: int
    ) -> None:
        response = client.patch(
            f"{BASE}/{connection}",
            headers=auth_headers,
            json={"version": 1, "endpoint": "https://other.invalid"},
        )
        assert response.status_code == 422

    def test_refuses_stale_rotation(
        self, client: TestClient, auth_headers: dict[str, str], connection: int
    ) -> None:
        payload = {"version": 1, "token": "replacement"}
        url = f"{BASE}/{connection}"
        assert client.patch(url, headers=auth_headers, json=payload).status_code == 200
        assert client.patch(url, headers=auth_headers, json=payload).status_code == 409

    def test_queues_probe(self, db_session: Session, probe: dict) -> None:
        job = db_session.get(Job, probe["job_id"])
        assert job is not None
        assert job.kind == JobKind.PRINTING_ENERGY
        assert job.subject_key == f"energy/{probe['probe_id']}"
        assert CREATE["token"] not in job.status_json

    def test_refuses_actor_substitution(
        self, client: TestClient, connection: int, probe: dict, db_session: Session
    ) -> None:
        response = client.get(
            f"{BASE}/{connection}/sensors",
            params={"probe_id": probe["probe_id"]},
            headers=_headers(db_session, admin=True),
        )
        assert response.status_code == 404

    def test_refuses_expired_probe(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        verified: str,
        probe: dict,
    ) -> None:
        row = db_session.get(EnergyWork, UUID(probe["probe_id"]))
        assert row is not None
        row.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        response = client.put(
            verified,
            headers=auth_headers,
            json={"probe_id": probe["probe_id"], "previous_id": None},
        )
        assert response.status_code == 409

    def test_persists_binding(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        verified: str,
        bound: int,
    ) -> None:
        data = client.get(verified, headers=auth_headers).json()
        assert data["id"] == bound
        assert data["physical_id"] == SELECTION["physical_id"]

    def test_pause_closes_binding(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        verified: str,
        bound: int,
        connection: int,
    ) -> None:
        response = client.post(
            f"{BASE}/{connection}/pause", headers=auth_headers, json={"version": 1}
        )
        assert response.status_code == 200
        assert client.get(verified, headers=auth_headers).json() is None

    def test_retire_erases_secret(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        connection: int,
    ) -> None:
        response = client.post(
            f"{BASE}/{connection}/retire", headers=auth_headers, json={"version": 1}
        )
        assert response.status_code == 200
        assert db_session.get(EnergyCredential, connection) is None

    def test_rejects_mismatched_selection(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        verified: str,
        probe: dict,
        db_session: Session,
    ) -> None:
        row = db_session.get(EnergyWork, UUID(probe["probe_id"]))
        assert row is not None
        row.selection = row.selection | {"energy_entity": "sensor.different"}
        db_session.commit()
        response = client.put(
            verified,
            headers=auth_headers,
            json={"probe_id": probe["probe_id"], "previous_id": None},
        )
        assert response.status_code == 409

    def test_rejects_stale_disconnect(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        verified: str,
        bound: int,
    ) -> None:
        response = client.delete(
            verified, headers=auth_headers, params={"previous_id": bound + 1}
        )
        assert response.status_code == 409
        assert client.get(verified, headers=auth_headers).json()["id"] == bound

    def test_shares_only_measurements(
        self, client: TestClient, verified: str, viewer
    ) -> None:
        _, headers = viewer
        response = client.get(verified.removesuffix("-binding"), headers=headers)
        assert response.status_code == 200
        assert response.json()["points"][0]["value"] == 0
        for private in [
            SELECTION["energy_entity"],
            SELECTION["physical_id"],
            "private-report",
            CREATE["endpoint"],
        ]:
            assert private not in response.text
        assert client.get(verified, headers=headers).status_code == 403

    def test_revocation_removes_access(
        self, client: TestClient, verified: str, viewer, db_session: Session
    ) -> None:
        grant, headers = viewer
        assert client.get(verified.removesuffix("-binding")).status_code == 401
        db_session.delete(grant)
        db_session.commit()
        assert (
            client.get(verified.removesuffix("-binding"), headers=headers).status_code
            == 403
        )

    def test_mqtt_requires_one_tls_telemetry_topic(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
    ) -> None:
        config = CREATE | {
            "provider": "tasmota",
            "endpoint": "mqtts://mqtt.invalid:8883",
            "username": "only-reader",
        }

        def post(data):
            result = client.post(BASE, headers=auth_headers, json=data)
            assert not any(
                secret in result.text
                for secret in ("only-reader", "mqtt.invalid", CREATE["token"])
            )
            return result

        assert (
            post(
                config | {"endpoint": "http://mqtt.invalid:1883", "allow_http": True}
            ).status_code
            == 422
        )
        assert post(config | {"username": None}).status_code == 422
        created = post(config)
        assert created.status_code == 201
        identity = created.json()["id"]
        key = db_session.get(EnergyCredential, identity)
        assert key and key.username == "only-reader"
        url = f"{BASE}/{identity}"
        for topic in [
            "tele/+/SENSOR",
            "tele/#",
            "cmnd/socket/POWER",
            "tele/plug/SENSOR/",
        ]:
            assert (
                client.post(
                    url + "/probe",
                    headers=auth_headers,
                    json={"version": 1, "physical_id": "plug", "topic": topic},
                ).status_code
                == 422
            )
        assert (
            client.post(
                url + "/probe", headers=auth_headers, json=SELECTION
            ).status_code
            == 422
        )
        response = client.post(
            url + "/probe",
            headers=auth_headers,
            json={"version": 1, "physical_id": "plug", "topic": "tele/plug/SENSOR"},
        )
        assert response.status_code == 202
        invalid = client.patch(
            url,
            headers=auth_headers,
            json={
                "version": 1,
                "endpoint": "http://mqtt.invalid",
                "allow_http": True,
                "token": "x",
            },
        )
        assert invalid.status_code == 422
