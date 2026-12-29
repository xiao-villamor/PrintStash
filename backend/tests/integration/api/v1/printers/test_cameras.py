"""Camera authority is independent from printer authority."""

import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from app.core.config import _overlay
from app.db.models import PrinterProvider, PrinterRole, User
from app.modules.printing.camera_media import network
from tests.factories import build_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers


class FrameBytes(httpx.AsyncByteStream):
    def __init__(self, value: bytes) -> None:
        self.value = value

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.value


class TestPrinterCameras:
    def test_camera_grants_are_independent(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session, name="Camera printer")
        other = build_printer(db_session, name="Other printer")
        base = f"/api/v1/printers/{printer.id}/cameras"
        manager = user_headers(db_session, "camera-manager")
        grant_printer(db_session, "camera-manager", printer, PrinterRole.ADMIN)
        user = db_session.exec(
            select(User).where(User.username == "camera-manager")
        ).one()
        permission = f"/api/v1/printers/{printer.id}/camera-permissions/{user.id}"

        created = client.post(
            base,
            headers=auth_headers,
            json={
                "name": "Bed",
                "kind": "http_snapshot",
                "url": "http://192.168.10.2/image",
            },
        )
        assert created.status_code == 201
        camera_id = created.json()["id"]
        camera = f"{base}/{camera_id}"
        assert client.get(base, headers=manager).status_code == 403
        assert (
            client.get(
                f"/api/v1/printers/{other.id}/cameras/{camera_id}/snapshot",
                headers=manager,
            ).status_code
            == 404
        )

        assert (
            client.put(
                permission, headers=auth_headers, json={"role": "view"}
            ).status_code
            == 204
        )
        assert client.get(base, headers=manager).json()["cameras"][0]["name"] == "Bed"
        assert (
            client.patch(camera, headers=manager, json={"name": "Top"}).status_code
            == 403
        )

        assert (
            client.put(
                permission, headers=auth_headers, json={"role": "manage"}
            ).status_code
            == 204
        )
        assert (
            client.patch(camera, headers=manager, json={"name": "Top"}).json()["name"]
            == "Top"
        )
        assert (
            client.patch(
                camera, headers=manager, json={"url": "http://192.168.10.3/image"}
            ).status_code
            == 403
        )
        assert client.delete(permission, headers=auth_headers).status_code == 204
        assert client.get(base, headers=manager).status_code == 403

    def test_camera_secrets_stay_private(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        printer = build_printer(db_session, name="Camera printer")
        base = f"/api/v1/printers/{printer.id}/cameras"
        calls = 0

        async def upstream(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            assert request.headers["Authorization"] == "Basic Y2FtZXJhOnN1cGVyc2VjcmV0"
            assert request.url.params["token"] == "secret-query-token"
            return httpx.Response(
                200, stream=FrameBytes(b"\xff\xd8\xff" + bytes([calls]) + b"\xff\xd9")
            )

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
        )
        payload = {
            "name": "Bed",
            "kind": "http_snapshot",
            "url": "http://192.168.10.2/image?token=secret-query-token",
            "credential": {
                "mode": "basic",
                "username": "camera",
                "password": "supersecret",
            },
        }
        rejected = client.post(
            base, headers=auth_headers, json={**payload, "kind": "invalid"}
        )
        assert rejected.status_code == 422
        created = client.post(base, headers=auth_headers, json=payload)
        assert created.status_code == 201
        read = client.get(base, headers=auth_headers)
        assert read.json()["cameras"][0]["has_credential"] is True
        assert read.json()["cameras"][0]["updated_at"].endswith("Z")
        for secret in ("secret-query-token", "supersecret"):
            assert all(
                secret not in value
                for value in (rejected.text, created.text, read.text, caplog.text)
            )

        raw = db_session.execute(
            text("SELECT url, credential FROM printer_cameras")
        ).one()
        assert "secret-query-token" not in raw.url
        assert "supersecret" not in raw.credential

        endpoint = f"{base}/{created.json()['id']}"
        first = client.get(f"{endpoint}/snapshot", headers=auth_headers)
        cached = client.get(f"{endpoint}/snapshot", headers=auth_headers)
        tested = client.post(f"{endpoint}/test", headers=auth_headers)
        assert first.status_code == cached.status_code == tested.status_code == 200
        assert first.headers["x-captured-at"] == cached.headers["x-captured-at"]
        assert first.headers["cache-control"] == "private, no-store"
        assert first.content == cached.content != tested.content
        assert calls == 2

        updated = client.patch(
            endpoint, headers=auth_headers, json={"credential": payload["credential"]}
        )
        assert updated.status_code == 200
        assert (
            client.get(f"{endpoint}/snapshot", headers=auth_headers).content
            != first.content
        )
        assert calls == 3

    def test_camera_primary_switch_respects_visibility(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session, name="Primary views")
        base = f"/api/v1/printers/{printer.id}/cameras"
        visitor = user_headers(db_session, "camera-only")
        user = db_session.exec(select(User).where(User.username == "camera-only")).one()
        grant = f"/api/v1/printers/{printer.id}/camera-permissions/{user.id}"
        assert (
            client.put(grant, headers=auth_headers, json={"role": "view"}).status_code
            == 204
        )

        def add(name: str) -> str:
            created = client.post(
                base,
                headers=auth_headers,
                json={
                    "name": name,
                    "kind": "mjpeg",
                    "url": "http://192.168.10.3/stream",
                    "is_primary": True,
                },
            )
            assert created.status_code == 201
            return created.json()["id"]

        first, second = add("Bed"), add("Nozzle")
        assert (
            client.get(f"/api/v1/printers/{printer.id}", headers=visitor).status_code
            == 403
        )
        rows = client.get(base, headers=visitor).json()["cameras"]
        assert [(row["id"], row["is_primary"]) for row in rows] == [
            (second, True),
            (first, False),
        ]
        disabled = client.patch(
            f"{base}/{second}", headers=auth_headers, json={"enabled": False}
        )
        assert disabled.status_code == 200
        assert disabled.json()["is_primary"] is False
        assert (
            client.get(f"{base}/{second}/snapshot", headers=visitor).status_code == 404
        )
        assert [
            row["id"] for row in client.get(base, headers=visitor).json()["cameras"]
        ] == [first]
        assert client.delete(f"{base}/{first}", headers=auth_headers).status_code == 204
        assert client.get(base, headers=visitor).json()["cameras"] == []

    def test_moonraker_import_freezes_relative_endpoints(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = build_printer(db_session, name="Camera Klipper")
        printer.moonraker_url = "http://192.168.10.5:7125"
        printer.api_key = "private-moonraker-key"
        db_session.add(printer)
        db_session.commit()
        base = f"/api/v1/printers/{printer.id}/cameras"
        advertised_path = "/old-snapshot"
        paths = []

        async def upstream(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path == "/server/webcams/list":
                assert request.headers["X-Api-Key"] == "private-moonraker-key"
                payload = {
                    "result": {
                        "webcams": [
                            {
                                "uid": "upper",
                                "name": "Top",
                                "snapshot_url": advertised_path,
                            }
                        ]
                    }
                }
                return httpx.Response(
                    200, stream=FrameBytes(json.dumps(payload).encode())
                )
            assert "X-Api-Key" not in request.headers
            return httpx.Response(200, stream=FrameBytes(b"\xff\xd8\xff\xff\xd9"))

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
        )
        webcams = client.get(f"{base}/advertised", headers=auth_headers)
        assert webcams.json() == [{"name": "Top", "id": "upper"}]
        created = client.post(
            base,
            headers=auth_headers,
            json={"name": "Upper", "kind": "moonraker_webcam", "webcam_id": "upper"},
        )
        assert created.status_code == 201
        advertised_path = "/new-snapshot"
        assert (
            client.get(
                f"{base}/{created.json()['id']}/snapshot", headers=auth_headers
            ).status_code
            == 200
        )
        assert paths == [
            "/server/webcams/list",
            "/server/webcams/list",
            "/old-snapshot",
        ]

    @pytest.mark.parametrize(
        ("source", "expected_calls"),
        [
            ("http://127.0.0.1/snapshot?token=blocked-secret", 0),
            ("http://192.168.10.2/snapshot?token=blocked-secret", 1),
        ],
    )
    def test_camera_fetch_stays_within_the_lan_policy(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        source: str,
        expected_calls: int,
    ) -> None:
        printer = build_printer(db_session, name="Restricted view")
        base = f"/api/v1/printers/{printer.id}/cameras"
        calls = 0

        async def upstream(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                302, headers={"location": "http://127.0.0.1/redirect-secret"}
            )

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
        )
        response = client.post(
            f"{base}/test",
            headers=auth_headers,
            json={"kind": "http_snapshot", "url": source},
        )
        assert response.status_code == 502
        assert calls == expected_calls
        for secret in ("blocked-secret", "redirect-secret"):
            assert secret not in response.text
            assert secret not in caplog.text

    def test_digest_camera_uses_challenge_headers(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = build_printer(db_session, name="Digest camera printer")
        calls = 0

        class UnreadableChallenge(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                raise AssertionError("The Digest challenge body must not be read")
                yield b""

        async def upstream(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(
                    401,
                    headers={
                        "WWW-Authenticate": 'Digest realm="camera", nonce="nonce", qop="auth"'
                    },
                    stream=UnreadableChallenge(),
                )
            assert request.headers["Authorization"].startswith(
                'Digest username="camera"'
            )
            return httpx.Response(200, stream=FrameBytes(b"\xff\xd8\xffframe\xff\xd9"))

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/cameras/test",
            headers=auth_headers,
            json={
                "kind": "http_snapshot",
                "url": "http://192.168.10.2/image",
                "credential": {
                    "mode": "digest",
                    "username": "camera",
                    "password": "secret-password",
                },
            },
        )
        assert response.status_code == 200
        assert calls == 2

    def test_gateway_camera_uses_the_bundled_loopback_gateway(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The all-in-one image runs go2rtc beside the API on loopback. The
        # operator's gateway is deployment configuration, not a camera source.
        printer = build_printer(db_session, name="Gateway printer")
        requests: list[httpx.Request] = []

        async def gateway(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, stream=FrameBytes(b"\xff\xd8\xffgw\xff\xd9"))
            return httpx.Response(200)

        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(gateway)
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/cameras/test",
            headers=auth_headers,
            json={"kind": "gateway", "url": "rtsp://192.168.10.5:554/live"},
        )

        assert response.status_code == 200
        assert response.content == b"\xff\xd8\xffgw\xff\xd9"
        registration, frame = requests[0], requests[1]
        assert (registration.method, registration.url.path) == ("PATCH", "/api/streams")
        assert registration.url.host == frame.url.host == "127.0.0.1"
        assert registration.url.params["src"] == "rtsp://192.168.10.5:554/live"
        assert frame.url.path == "/api/frame.jpeg"

    def test_the_camera_of_an_x1_is_read_with_the_saved_connection(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = build_printer(
            db_session,
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="192.168.10.5",
            bambu_serial="00M00A000000001",
            bambu_access_code="31415926",
        )
        requests: list[httpx.Request] = []

        async def gateway(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, stream=FrameBytes(b"\xff\xd8\xffx1\xff\xd9"))
            return httpx.Response(200)

        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(gateway)
        )
        base = f"/api/v1/printers/{printer.id}/cameras"
        added = client.post(
            base,
            headers=auth_headers,
            json={"name": "Inside", "kind": "bambu_chamber", "is_primary": True},
        )
        shown = client.get(
            f"{base}/{added.json()['id']}/snapshot", headers=auth_headers
        )

        assert (added.status_code, added.json()["can_live"]) == (201, True)
        assert shown.content == b"\xff\xd8\xffx1\xff\xd9"
        assert requests[0].url.params["src"] == (
            "rtspx://bblp:31415926@192.168.10.5:322/streaming/live/1"
        )
        assert "31415926" not in added.text

    def test_gateway_source_stays_within_the_lan_policy(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Trusting the gateway's own address must not let a source reach it.
        printer = build_printer(db_session, name="Gateway loopback source")
        requests: list[httpx.Request] = []

        async def gateway(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200)

        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(gateway)
        )
        response = client.post(
            f"/api/v1/printers/{printer.id}/cameras/test",
            headers=auth_headers,
            json={"kind": "gateway", "url": "rtsp://127.0.0.1:8554/live"},
        )

        assert response.status_code == 502
        assert requests == []


class TestCameraReads:
    def test_lists_printers_with_cameras(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session, name="Watched printer")
        build_printer(db_session, name="Unwatched printer")
        created = client.post(
            f"/api/v1/printers/{printer.id}/cameras",
            headers=auth_headers,
            json={
                "name": "Bed",
                "kind": "http_snapshot",
                "url": "http://192.168.10.2/image",
            },
        )
        assert created.status_code == 201

        response = client.get("/api/v1/printer-camera-access", headers=auth_headers)

        assert response.status_code == 200
        assert response.json() == [printer.id]

    def test_lists_camera_grants(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session, name="Shared camera printer")
        user_headers(db_session, "camera-viewer")
        viewer = db_session.exec(
            select(User).where(User.username == "camera-viewer")
        ).one()
        permissions = f"/api/v1/printers/{printer.id}/camera-permissions"
        assert (
            client.put(
                f"{permissions}/{viewer.id}",
                headers=auth_headers,
                json={"role": "view"},
            ).status_code
            == 204
        )

        response = client.get(permissions, headers=auth_headers)

        assert response.status_code == 200
        assert [(row["user_id"], row["role"]) for row in response.json()] == [
            (viewer.id, "view")
        ]

    def test_refuses_live_view_of_a_snapshot_source(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session, name="Snapshot printer")
        base = f"/api/v1/printers/{printer.id}/cameras"
        created = client.post(
            base,
            headers=auth_headers,
            json={
                "name": "Bed",
                "kind": "http_snapshot",
                "url": "http://192.168.10.2/image",
            },
        )

        response = client.get(
            f"{base}/{created.json()['id']}/live", headers=auth_headers
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "camera_live_unavailable"
        assert response.headers["Cache-Control"] == "private, no-store"


class TestUnavailableMoonrakerWebcams:
    @pytest.fixture
    def base(self, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> str:
        printer = build_printer(db_session, name="Offline Klipper")
        printer.moonraker_url = "http://192.168.10.5:7125"
        db_session.add(printer)
        db_session.commit()

        async def upstream(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, stream=FrameBytes(b"internal error"))

        monkeypatch.setattr(
            network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
        )
        return f"/api/v1/printers/{printer.id}/cameras"

    def test_reports_unavailable_advertised_webcams(
        self, client: TestClient, auth_headers: dict[str, str], base: str
    ) -> None:
        response = client.get(f"{base}/advertised", headers=auth_headers)

        assert response.status_code == 502
        assert response.json()["detail"] == "camera_bad_response"

    def test_refuses_to_add_an_unreachable_webcam(
        self, client: TestClient, auth_headers: dict[str, str], base: str
    ) -> None:
        response = client.post(
            base,
            headers=auth_headers,
            json={"name": "Upper", "kind": "moonraker_webcam", "webcam_id": "upper"},
        )

        assert response.status_code == 502
        assert response.json()["detail"] == "camera_bad_response"
        assert client.get(base, headers=auth_headers).json()["cameras"] == []

    def test_reports_an_unreachable_draft_webcam(
        self, client: TestClient, auth_headers: dict[str, str], base: str
    ) -> None:
        response = client.post(
            f"{base}/test",
            headers=auth_headers,
            json={"kind": "moonraker_webcam", "webcam_id": "upper"},
        )

        assert response.status_code == 502
        assert response.json()["detail"] == "camera_bad_response"
        assert response.headers["Cache-Control"] == "private, no-store"
