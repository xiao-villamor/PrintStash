"""Two independent HTTP processes share a vault through the normal application."""

import hashlib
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
from sqlalchemy import update
from sqlmodel import Session, create_engine
from websockets.sync.client import connect

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import SystemConfig
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.e2e._processes import vault_environment
from tests.factories import content
from tests.factories.identity import PASSWORD, build_user
from tests.factories.library import build_model
from tests.factories.ops import build_system_config, build_work_fence
from tests.paths import BACKEND_DIR

pytestmark = pytest.mark.postgres


@contextmanager
def _api(root, url):
    root.mkdir()
    env = vault_environment(root.parent, url)
    env.update(
        VAULT_SHARED_STORAGE="true",
        VAULT_JWT_SECRET="",
        VAULT_PROCESS_ROLE="api",
        VAULT_API_RUNS_JOBS="false",
        VAULT_DATA_ROOT=str(root.parent),
        VAULT_ARTIFACT_CACHE_ROOT=str(root / "cache"),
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
def apis(tmp_path_factory):
    url = fresh_postgres_database("apis")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    root = tmp_path_factory.mktemp("apis")
    with ExitStack() as stack:
        stack.callback(engine.dispose)
        with Session(engine) as session:
            build_system_config(
                session, id=1, configured_at=utcnow(), storage_identity="a" * 64
            )
            build_user(session, "editor", superuser=True)
            model = build_model(session)
            path = f"models/{model.id}"
        first = stack.enter_context(_api(root / "a", url))
        second = stack.enter_context(_api(root / "b", url))
        credentials = first.post(
            "auth/login", json={"username": "editor", "password": PASSWORD}
        )
        assert credentials.status_code == 200, credentials.text
        headers = {"Authorization": "Bearer " + credentials.json()["access_token"]}
        first.headers.update(headers)
        second.headers.update(headers)
        yield first, second, path, engine


class TestStatelessAPI:
    def test_edit_moves_between_processes(self, apis):
        first, second, path, _ = apis
        base = first.get(path)
        assert base.status_code == 200, base.text
        saved = second.patch(
            path,
            headers={"If-Match": base.headers["etag"]},
            json={"description": "bracket"},
        )
        assert saved.status_code == 200, saved.text
        assert first.get(path).json()["description"] == "bracket"

    def test_concurrent_editors_have_one_winner(self, apis):
        first, second, path, engine = apis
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

    def test_conditional_edit_requires_a_version(self, apis):
        first, _, path, _ = apis
        assert (
            first.patch(
                path,
                headers={"X-PrintStash-Edit-Contract": "conditional-v1"},
                json={"description": "overwrite"},
            ).status_code
            == 428
        )

    def test_stale_edit_is_refused_on_another_api(self, apis):
        first, second, path, _ = apis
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

    def test_websocket_redeems_a_peer_ticket(self, apis):
        first, second, _, _ = apis
        ticket = first.post("events/ticket").json()["ticket"]
        with connect(
            f"ws://127.0.0.1:{second.base_url.port}/api/v1/events/ws?ticket={ticket}",
            proxy=None,
        ) as ws:
            assert json.loads(ws.recv(timeout=10)) == {"type": "resync"}

    def test_refresh_window_spans_processes(self, apis):
        first, second, _, _ = apis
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

    def test_logout_revokes_a_session_on_the_peer(self, apis):
        first, second, _, engine = apis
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

    def test_every_process_serves_the_full_application(self, apis):
        first, second, _, _ = apis
        for client in (first, second):
            for path in (
                "setup/status",
                "admin/users",
                "printers",
                "config",
                "health",
                "fleet/summary",
            ):
                result = client.get(path)
                assert result.status_code == 200, (path, result.text)

    def test_pairing_limit_spans_processes(self, apis):
        first, second, _, _ = apis
        for client in [first, second] * 5:
            assert client.post("browser-pairings/claim", json={}).status_code == 422
        assert second.post("browser-pairings/claim", json={}).status_code == 429

    def test_configuration_refreshes_on_the_next_request(self, apis):
        first, second, _, engine = apis
        with Session(engine) as session:
            session.execute(
                update(SystemConfig)
                .filter_by(id=1)
                .values(
                    oidc_enabled=True,
                    oidc_client_id="client",
                    oidc_issuer_url="https://id.example.org",
                    updated_at=utcnow(),
                )
            )
            session.commit()
        for client in (first, second):
            assert client.get("auth/providers").json()["oidc_enabled"] is True

    def test_recovery_login_limit_spans_processes(self, apis):
        first, second, _, engine = apis
        with Session(engine) as session:
            fence = build_work_fence(session, "restore")
            try:
                for client in [first, second] * 5:
                    assert client.post("auth/login", json={}).status_code == 422
                assert second.post("auth/login", json={}).status_code == 429
            finally:
                session.delete(fence)
                session.commit()

    def test_restore_refuses_writes(self, apis):
        first, _, path, engine = apis
        with Session(engine) as session:
            fence = build_work_fence(session, "restore")
            try:
                assert (
                    first.patch(path, json={"description": "unsafe"}).status_code == 503
                )
            finally:
                session.delete(fence)
                session.commit()


class TestUploadContinuity:
    def test_upload_survives_the_originating_process(self, tmp_path):
        url = fresh_postgres_database("upload_restart")
        run_migrations(url)
        payload = content.ascii_stl()
        digest = hashlib.sha256(payload).hexdigest()
        origin = {"Host": "testserver", "Origin": "http://testserver"}
        with _api(tmp_path / "survivor", url) as replacement:
            with _api(tmp_path / "first", url) as first:
                ticket = replacement.post("setup/session", headers=origin)
                assert ticket.status_code == 200, ticket.text
                signed = first.post(
                    "setup",
                    json={
                        "username": "owner",
                        "password": PASSWORD,
                        "storage_backend": "local",
                    },
                    headers={
                        **origin,
                        "X-PrintStash-Setup-CSRF": ticket.json()["csrf"],
                        "Cookie": "printstash_setup="
                        + ticket.cookies["printstash_setup"],
                    },
                )
                assert signed.status_code == 201, signed.text
                assert signed.json()["storage_ready"]
                headers = {"Authorization": "Bearer " + signed.json()["access_token"]}
                first.headers.update(headers)
                created = first.post(
                    "artifact-uploads",
                    json={
                        "purpose": "model",
                        "target_role": "new_model",
                        "filename": "cube.stl",
                        "media_type": "model/stl",
                        "size_bytes": len(payload),
                        "sha256": digest,
                    },
                )
                assert created.status_code == 201, created.text
                path = "artifact-uploads/" + created.json()["id"]
                received = first.put(
                    path + "/chunks/0",
                    params={"offset": 0, "length": len(payload), "sha256": digest},
                    content=payload,
                )
                assert received.is_success, received.text
            replacement.headers.update(headers)
            assert replacement.get(path).json()["received_bytes"] == len(payload)
            finalized = replacement.post(path + "/finalize")
            assert finalized.is_success, finalized.text
            assert finalized.json()["job_id"] is not None
