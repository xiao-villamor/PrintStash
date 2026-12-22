"""E2E: a revocation committed by another process ends an open WebSocket.

Several API processes can serve one vault, and the process that signs a user
out is rarely the one holding their sockets. Here the second process shares
nothing with the first but the database file, and the clock is the shipped one.
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.live_access import MAX_AGE_SECONDS
from app.modules.identity.auth import create_access_token
from tests.e2e._processes import vault_environment
from tests.factories import build_user
from tests.paths import BACKEND_DIR

SIGN_OUT = """
import sys
from app.db.session import get_session_factory
from app.modules.identity.auth import get_user_by_username, invalidate_user_sessions
with get_session_factory().scoped_session() as session:
    invalidate_user_sessions(session, get_user_by_username(session, sys.argv[1]))
    session.commit()
"""


@pytest.fixture
def client(e2e_db, app) -> TestClient:
    return TestClient(app)


class TestRevocationFromAnotherProcess:
    def test_closes_the_socket_within_the_stated_bound(
        self, client, e2e_db, tmp_path
    ) -> None:
        user = build_user(e2e_db, "watched-from-afar")
        token = create_access_token(user.id, user.username, scope="write")
        ticket = client.post(
            "/api/v1/events/ticket", headers={"Authorization": f"Bearer {token}"}
        ).json()["ticket"]
        with client.websocket_connect(f"/api/v1/events/ws?ticket={ticket}") as ws:
            assert ws.receive_json() == {"type": "resync"}

            subprocess.run(
                [sys.executable, "-c", SIGN_OUT, user.username],
                cwd=BACKEND_DIR,
                env=vault_environment(tmp_path, f"sqlite:///{tmp_path}/e2e.sqlite"),
                check=True,
                timeout=120,
            )
            committed_at = time.monotonic()
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()

        assert closed.value.code == 1008
        assert time.monotonic() - committed_at < MAX_AGE_SECONDS
