"""Two independent HTTP processes share a vault without sharing a data root."""

import json
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from threading import Barrier

import httpx
import pytest
from sqlmodel import Session, create_engine
from websockets.sync.client import connect

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import LibraryRevision
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.e2e._processes import vault_environment
from tests.factories.identity import PASSWORD, build_user
from tests.factories.library import build_model
from tests.factories.ops import build_system_config, build_work_fence
from tests.paths import BACKEND_DIR

pytestmark = pytest.mark.postgres


@contextmanager
def _replica(root, url):
    root.mkdir()
    env = vault_environment(root, url)
    env.update(
        VAULT_API_SURFACE="stateless",
        VAULT_PROCESS_ROLE="api",
        VAULT_API_RUNS_JOBS="false",
        VAULT_DATA_ROOT=str(root),
        VAULT_JWT_SECRET="replica-signing-key-with-at-least-32-bytes",
    )
    with socket.socket() as sock, (root / "log").open("w+") as log:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--fd",
                str(sock.fileno()),
            ],
            cwd=BACKEND_DIR,
            env=env,
            pass_fds=(sock.fileno(),),
            stdout=log,
            stderr=log,
        )
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}/api/v1/", timeout=30, trust_env=False
        ) as client:
            try:
                deadline = time.monotonic() + 180
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get("auth/me").status_code == 401:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                else:
                    log.seek(0)
                    pytest.fail(log.read()[-3000:])
                yield client
            finally:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


@pytest.fixture(scope="module")
def replicas(tmp_path_factory):
    url = fresh_postgres_database("replicas")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    root = tmp_path_factory.mktemp("replicas")
    with ExitStack() as stack:
        stack.callback(engine.dispose)
        with Session(engine) as session:
            build_system_config(
                session, id=1, configured_at=utcnow(), storage_identity="a" * 64
            )
            build_user(session, "editor", superuser=True)
            model = build_model(session)
            path = f"models/{model.id}"
        first = stack.enter_context(_replica(root / "a", url))
        second = stack.enter_context(_replica(root / "b", url))
        credentials = first.post(
            "auth/login", json={"username": "editor", "password": PASSWORD}
        )
        assert credentials.status_code == 200, credentials.text
        headers = {"Authorization": "Bearer " + credentials.json()["access_token"]}
        first.headers.update(headers)
        second.headers.update(headers)
        yield first, second, path, engine


class TestStatelessAPI:
    def test_edit_moves_between_processes(self, replicas):
        first, second, path, _ = replicas
        base = first.get(path)
        assert base.status_code == 200, base.text
        saved = second.patch(
            path,
            headers={"If-Match": base.headers["etag"]},
            json={"description": "bracket"},
        )
        assert saved.status_code == 200, saved.text
        assert first.get(path).json()["description"] == "bracket"

    def test_concurrent_editors_have_one_winner(self, replicas):
        first, second, path, engine = replicas
        with Session(engine) as session:
            build_user(session, "peer", superuser=True)
        with httpx.Client(
            base_url=second.base_url, timeout=30, trust_env=False
        ) as peer:
            login = peer.post(
                "auth/login", json={"username": "peer", "password": PASSWORD}
            )
            peer.headers["Authorization"] = "Bearer " + login.json()["access_token"]
            barrier = Barrier(2, timeout=30)

            def edit(client, value):
                version = client.get(path).headers["etag"]
                barrier.wait()
                return client.patch(
                    path, headers={"If-Match": version}, json={"description": value}
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(edit, [first, peer], ["editor", "peer"]))
            assert sorted(result.status_code for result in results) == [200, 412]
            winner = next(
                r.json()["description"] for r in results if r.status_code == 200
            )
            assert first.get(path).json()["description"] == winner

    def test_unversioned_edit_is_refused(self, replicas):
        first, _, path, _ = replicas
        assert first.patch(path, json={"description": "overwrite"}).status_code == 428

    def test_stale_edit_is_refused_on_another_replica(self, replicas):
        first, second, path, _ = replicas
        headers = {"If-Match": first.get(path).headers["etag"]}
        assert (
            second.patch(
                path, headers=headers, json={"description": "winner"}
            ).status_code
            == 200
        )
        assert (
            first.patch(path, headers=headers, json={"description": "late"}).status_code
            == 412
        )
        assert first.get(path).json()["description"] == "winner"

    def test_websocket_redeems_a_peer_ticket(self, replicas):
        first, second, _, _ = replicas
        ticket = first.post("events/ticket").json()["ticket"]
        with connect(
            f"ws://127.0.0.1:{second.base_url.port}/api/v1/events/ws?ticket={ticket}",
            proxy=None,
        ) as ws:
            assert json.loads(ws.recv(timeout=10)) == {"type": "resync"}

    def test_refresh_window_spans_processes(self, replicas):
        first, second, _, _ = replicas
        for client in [first, second] * 5:
            assert (
                client.post(
                    "auth/refresh", json={"refresh_token": "unused"}
                ).status_code
                == 401
            )
        assert (
            first.post("auth/refresh", json={"refresh_token": "unused"}).status_code
            == 429
        )

    def test_logout_revokes_a_session_on_the_peer(self, replicas):
        first, second, _, engine = replicas
        with Session(engine) as session:
            build_user(session, "other")
        with httpx.Client(timeout=30, trust_env=False) as client:
            signed = client.post(
                first.base_url.join("auth/login"),
                json={"username": "other", "password": PASSWORD},
            )
            token = {"Authorization": "Bearer " + signed.json()["access_token"]}
            assert (
                client.get(second.base_url.join("auth/me"), headers=token).status_code
                == 200
            )
            assert (
                client.post(
                    first.base_url.join("auth/logout"), headers=token
                ).status_code
                == 200
            )
            assert (
                client.get(second.base_url.join("auth/me"), headers=token).status_code
                == 401
            )

    def test_replica_rejects_replaced_vault(self, replicas):
        first, _, path, engine = replicas
        with Session(engine) as session:
            revision = session.get(LibraryRevision, 1)
            epoch = revision.epoch
            revision.epoch = "a" * 32
            session.commit()
            try:
                assert first.get(path).status_code == 503
            finally:
                revision.epoch = epoch
                session.commit()

    def test_setup_stays_on_the_owner(self, replicas):
        first, _, _, _ = replicas
        assert first.post("setup/session").status_code == 404

    def test_restore_refuses_replica_traffic(self, replicas):
        first, _, path, engine = replicas
        with Session(engine) as session:
            fence = build_work_fence(session, "restore")
            try:
                assert first.get(path).status_code == 503
            finally:
                session.delete(fence)
                session.commit()
