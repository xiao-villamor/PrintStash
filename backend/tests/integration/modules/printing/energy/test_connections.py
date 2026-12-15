"""Energy connection changes are admin-only and versioned.

The API tests drive the common paths. These rows pin the service refusals and
the credential rotation that moves a connection to a new destination.
"""

import pytest
from sqlmodel import Session

from app.core.errors import OperationError
from app.db.models.energy import EnergyCredential, EnergyHealth, EnergyProvider
from app.modules.printing.energy import connections
from app.schemas.energy import ConnectionCreate, ConnectionPatch, ProbeRequest

_HA = ConnectionCreate(
    name="Workshop",
    provider=EnergyProvider.HOME_ASSISTANT,
    endpoint="https://ha.invalid",
    token="fake-secret-for-testing",
)


@pytest.fixture
def admin(make_user):
    return make_user("energy-admin", superuser=True)


def _code(error: pytest.ExceptionInfo[OperationError]) -> str:
    return error.value.code


class TestConnectionAuthority:
    def test_refuses_a_member_without_admin_rights(
        self, db_session: Session, make_user
    ) -> None:
        member = make_user("energy-member")

        with pytest.raises(OperationError) as error:
            connections.create(db_session, member, _HA)

        assert _code(error) == "admin_required"

    def test_reports_an_unknown_connection(self, db_session: Session) -> None:
        with pytest.raises(OperationError) as error:
            connections.connection(db_session, 999_999)

        assert _code(error) == "energy_connection_not_found"


class TestConnectionLifecycle:
    def test_resumes_only_a_paused_connection(self, db_session: Session, admin) -> None:
        created = connections.create(db_session, admin, _HA)

        with pytest.raises(OperationError) as error:
            connections.change(db_session, admin, created.id, 1, "resume")
        db_session.rollback()
        paused = connections.change(db_session, admin, created.id, 1, "pause")
        resumed = connections.change(db_session, admin, created.id, 2, "resume")

        assert _code(error) == "energy_not_paused"
        assert paused.health == EnergyHealth.PAUSED
        assert (resumed.health, resumed.version) == (EnergyHealth.DRAFT, 3)

    def test_refuses_a_probe_while_paused(self, db_session: Session, admin) -> None:
        created = connections.create(db_session, admin, _HA)
        connections.change(db_session, admin, created.id, 1, "pause")
        probe = ProbeRequest(
            version=2, energy_entity="sensor.plug_energy", physical_id="outlet-1"
        )

        with pytest.raises(OperationError) as error:
            connections.queue_probe(db_session, admin, created.id, probe)

        assert _code(error) == "energy_paused"


class TestCredentialRotation:
    def test_home_assistant_keeps_a_token(self, db_session: Session, admin) -> None:
        created = connections.create(db_session, admin, _HA)

        with pytest.raises(OperationError) as error:
            connections.edit(
                db_session, admin, created.id, ConnectionPatch(version=1, token=None)
            )

        assert _code(error) == "energy_token_required"

    def test_moves_to_a_new_destination(self, db_session: Session, admin) -> None:
        created = connections.create(db_session, admin, _HA)
        patch = ConnectionPatch(
            version=1,
            endpoint="http://ha-2.invalid",
            allow_http=True,
            token="rotated-secret-for-testing",
        )

        edited = connections.edit(db_session, admin, created.id, patch)

        credential = db_session.get(EnergyCredential, created.id)
        assert credential is not None
        assert credential.endpoint == "http://ha-2.invalid"
        assert (edited.allow_http, edited.last_success) == (True, None)
        assert (edited.health, edited.version) == (EnergyHealth.DRAFT, 2)
