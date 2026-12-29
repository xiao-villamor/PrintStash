"""Camera configuration accepts only sources the printer and deployment can serve.

The API tests cover the happy paths and grant independence. These rows defend the
refusals: each invalid source, stale printer version, or grant edge answers with
one stable error code and leaves the stored cameras unchanged.
"""

import json
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models import PrinterCamera, PrinterProvider
from app.db.models.cameras import (
    CameraHardware,
    CameraHttpAuth,
    CameraKind,
    CameraRole,
    CameraTranscode,
)
from app.modules.printing import cameras
from app.modules.printing.camera_media import network
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.printing.camera_media.sources import CameraSource
from app.schemas.printer_cameras import (
    CameraCreate,
    CameraCredential,
    CameraSourceInput,
    CameraUpdate,
)

SNAPSHOT = "http://192.168.10.2/image"
GATEWAY_URL = "http://127.0.0.1:1984"


def _code(error: pytest.ExceptionInfo[OperationError]) -> str:
    return error.value.code


def _source(
    kind: CameraKind = CameraKind.HTTP_SNAPSHOT, **fields: object
) -> CameraSourceInput:
    if "url" in fields and isinstance(fields["url"], str):
        fields["url"] = SecretStr(fields["url"])
    return CameraSourceInput(kind=kind, **fields)


def _add_camera(db_session, admin, printer, **fields: object):
    payload = CameraCreate(
        name=str(fields.pop("name", "Bed")),
        kind=CameraKind.HTTP_SNAPSHOT,
        url=SecretStr(SNAPSHOT),
        **fields,
    )
    source = CameraSource(CameraKind.HTTP_SNAPSHOT, url=SNAPSHOT)
    return cameras.create(
        db_session, admin, printer.id, payload, source, printer.edit_version
    )


class _Body(httpx.AsyncByteStream):
    def __init__(self, value: bytes) -> None:
        self.value = value

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.value


def _webcams(monkeypatch: pytest.MonkeyPatch, reply: httpx.Response) -> None:
    async def upstream(_request: httpx.Request) -> httpx.Response:
        return reply

    monkeypatch.setattr(
        network, "pinned_transport", lambda _: httpx.MockTransport(upstream)
    )


def _webcam_list(*webcams: dict[str, object]) -> httpx.Response:
    body = json.dumps({"result": {"webcams": list(webcams)}}).encode()
    return httpx.Response(200, stream=_Body(body))


@pytest.fixture
def admin(make_user):
    return make_user("camera-admin", superuser=True)


class TestPrinterLookup:
    def test_refuses_a_missing_printer(self, db_session: Session, admin) -> None:
        with pytest.raises(OperationError) as refused:
            cameras.catalog(db_session, admin, 999_999)

        assert _code(refused) == "printer_not_found"


class TestVisibleCameraPrinters:
    def test_lists_nothing_for_a_user_without_printers(
        self, db_session: Session, make_user
    ) -> None:
        assert (
            cameras.visible_camera_printers(db_session, make_user("no-printers")) == []
        )

    def test_lists_only_printers_with_a_camera_grant_for_a_user(
        self,
        db_session: Session,
        admin,
        make_printer,
        make_user,
        grant_printer_role,
    ) -> None:
        viewer = make_user("camera-viewer")
        granted = make_printer("Granted camera")
        printer_only = make_printer("Printer grant only")
        for printer in (granted, printer_only):
            _add_camera(db_session, admin, printer)
            grant_printer_role(viewer, printer)
        cameras.set_permission(
            db_session, admin, granted.id, viewer.id, CameraRole.VIEW
        )

        assert cameras.visible_camera_printers(db_session, viewer) == [granted.id]

    def test_lists_enabled_cameras_for_a_superuser(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        hidden = make_printer("Disabled camera printer")
        _add_camera(db_session, admin, printer)
        _add_camera(db_session, admin, hidden, enabled=False)

        assert cameras.visible_camera_printers(db_session, admin) == [printer.id]


class TestDirectSources:
    @pytest.mark.parametrize(
        "url",
        ["http://192.168.10.2/image#frame", "ftp://192.168.10.2/image"],
        ids=["fragment", "scheme"],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_unusable_direct_url(
        self, db_session: Session, admin, make_printer, url: str
    ) -> None:
        printer = make_printer("Direct camera printer")

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session, admin, printer.id, _source(url=url)
            )

        assert _code(refused) == "camera_invalid_source"

    @pytest.mark.asyncio
    async def test_requires_a_url_for_a_direct_camera(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Direct camera printer")

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, _source())

        assert _code(refused) == "camera_source_required"

    @pytest.mark.asyncio
    async def test_refuses_transcoding_a_direct_camera(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Direct camera printer")
        payload = _source(url=SNAPSHOT, transcode=CameraTranscode.H264)

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, payload)

        assert _code(refused) == "camera_invalid_transcode"


class TestGatewaySources:
    @pytest.mark.asyncio
    async def test_refuses_a_gateway_camera_without_a_gateway(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", "")
        printer = make_printer("Gateway printer")
        payload = _source(CameraKind.GATEWAY, url="rtsp://192.168.10.5/live")

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, payload)

        assert _code(refused) == "camera_gateway_unconfigured"

    @pytest.mark.parametrize(
        ("url", "mode"),
        [
            ("http://192.168.10.5/live", CameraHttpAuth.DIGEST),
            ("rtsp://192.168.10.5/live", CameraHttpAuth.BASIC),
            ("http://user@192.168.10.5/live", CameraHttpAuth.BASIC),
        ],
        ids=["digest", "non-http-credential", "inline-user"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_gateway_credential_it_cannot_forward(
        self,
        db_session: Session,
        admin,
        make_printer,
        monkeypatch: pytest.MonkeyPatch,
        url: str,
        mode: CameraHttpAuth,
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        printer = make_printer("Gateway printer")
        credential = CameraCredential(
            mode=mode, username=SecretStr("camera"), password=SecretStr("secret")
        )
        payload = _source(CameraKind.GATEWAY, url=url, credential=credential)

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, payload)

        assert _code(refused) == "camera_invalid_source"

    @pytest.mark.asyncio
    async def test_refuses_hardware_without_transcoding(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        printer = make_printer("Gateway printer")
        payload = _source(
            CameraKind.GATEWAY,
            url="rtsp://192.168.10.5/live",
            hardware=CameraHardware.VAAPI,
        )

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, payload)

        assert _code(refused) == "camera_invalid_transcode"

    @pytest.mark.asyncio
    async def test_accepts_a_basic_credential_for_an_http_gateway_source(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", "http://127.0.0.1:1984")
        printer = make_printer("Gateway printer")
        credential = CameraCredential(
            mode=CameraHttpAuth.BASIC,
            username=SecretStr("camera"),
            password=SecretStr("pw"),
        )
        payload = _source(
            CameraKind.GATEWAY,
            url="http://192.168.10.5/live",
            credential=credential,
            transcode=CameraTranscode.H264,
            hardware=CameraHardware.AUTO,
        )

        source, version = await cameras.prepare_source(
            db_session, admin, printer.id, payload
        )

        assert (source.kind, source.url, version) == (
            CameraKind.GATEWAY,
            "http://192.168.10.5/live",
            printer.edit_version,
        )


class TestBambuChamber:
    @pytest.mark.asyncio
    async def test_uses_the_printer_connection_with_a_bracketed_ipv6_host(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer(
            "Bambu", provider=PrinterProvider.BAMBU_LAN, bambu_host="fd00::5"
        )

        source, _ = await cameras.prepare_source(
            db_session, admin, printer.id, _source(CameraKind.BAMBU_CHAMBER)
        )

        assert source.url == "https://[fd00::5]:6000"
        assert source.serial == printer.bambu_serial

    @pytest.mark.parametrize(
        "fields",
        [
            {"url": SNAPSHOT},
            {"webcam_id": "upper"},
        ],
        ids=["url", "webcam"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_chamber_with_its_own_source(
        self, db_session: Session, admin, make_printer, fields: dict[str, object]
    ) -> None:
        printer = make_printer("Bambu", provider=PrinterProvider.BAMBU_LAN)

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session,
                admin,
                printer.id,
                _source(CameraKind.BAMBU_CHAMBER, **fields),
            )

        assert _code(refused) == "camera_invalid_source"

    @pytest.mark.asyncio
    async def test_refuses_transcoding_the_chamber(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Bambu", provider=PrinterProvider.BAMBU_LAN)
        payload = _source(CameraKind.BAMBU_CHAMBER, transcode=CameraTranscode.MJPEG)

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(db_session, admin, printer.id, payload)

        assert _code(refused) == "camera_invalid_transcode"

    @pytest.mark.parametrize(
        ("serial", "gateway", "available"),
        [
            pytest.param("01P00A000000001", "", True, id="P1S"),
            pytest.param("ZZZ00A000000001", "", True, id="unlisted-model"),
            pytest.param("00M00A000000001", "", False, id="X1C-without-go2rtc"),
            pytest.param("00M00A000000001", GATEWAY_URL, True, id="X1C"),
            pytest.param("22E00A000000001", GATEWAY_URL, True, id="P2S"),
        ],
    )
    def test_offers_the_built_in_camera_only_where_it_can_be_read(
        self,
        db_session: Session,
        admin,
        make_printer,
        monkeypatch: pytest.MonkeyPatch,
        serial: str,
        gateway: str,
        available: bool,
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", gateway)
        printer = make_printer(
            "Bambu", provider=PrinterProvider.BAMBU_LAN, bambu_serial=serial
        )

        shown = cameras.catalog(db_session, admin, printer.id)

        assert shown.chamber_available is available

    @pytest.mark.asyncio
    async def test_reads_an_rtsp_camera_with_the_saved_connection(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", GATEWAY_URL)
        printer = make_printer(
            "X1",
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="192.0.2.10",
            bambu_serial="00M00A000000001",
            bambu_access_code="31415926",
        )

        source, _ = await cameras.prepare_source(
            db_session, admin, printer.id, _source(CameraKind.BAMBU_CHAMBER)
        )

        assert (source.url, json.loads(source.credential or "")) == (
            "rtspx://192.0.2.10:322/streaming/live/1",
            ["basic", "bblp", "31415926"],
        )
        assert (source.through_gateway, source.can_live) == (True, True)

    @pytest.mark.asyncio
    async def test_stores_no_address_or_code_for_an_rtsp_camera(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", GATEWAY_URL)
        printer = make_printer(
            "X1", provider=PrinterProvider.BAMBU_LAN, bambu_serial="00M00A000000001"
        )
        payload = CameraCreate(name="Inside", kind=CameraKind.BAMBU_CHAMBER)
        source, version = await cameras.prepare_source(
            db_session, admin, printer.id, payload
        )

        shown = cameras.create(db_session, admin, printer.id, payload, source, version)

        saved = db_session.get(PrinterCamera, shown.id)
        assert saved is not None
        assert (saved.url, saved.stream_url, saved.credential) == (None, None, None)
        assert shown.can_live is True

    @pytest.mark.asyncio
    async def test_an_rtsp_camera_needs_go2rtc(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "camera_gateway_url", "")
        printer = make_printer(
            "X1", provider=PrinterProvider.BAMBU_LAN, bambu_serial="00M00A000000001"
        )

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session, admin, printer.id, _source(CameraKind.BAMBU_CHAMBER)
            )

        assert _code(refused) == "camera_gateway_unconfigured"

    @pytest.mark.asyncio
    async def test_requires_a_bambu_printer(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Klipper")

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session, admin, printer.id, _source(CameraKind.BAMBU_CHAMBER)
            )

        assert _code(refused) == "camera_bambu_required"


class TestMoonrakerWebcams:
    @pytest.mark.asyncio
    async def test_requires_a_webcam_choice(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Klipper")

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session, admin, printer.id, _source(CameraKind.MOONRAKER_WEBCAM)
            )

        assert _code(refused) == "camera_webcam_required"

    @pytest.mark.asyncio
    async def test_requires_a_moonraker_printer(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Bambu", provider=PrinterProvider.BAMBU_LAN)

        with pytest.raises(OperationError) as refused:
            await cameras.advertise(db_session, admin, printer.id)

        assert _code(refused) == "camera_moonraker_required"

    @pytest.mark.asyncio
    async def test_refuses_a_webcam_the_printer_no_longer_lists(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = make_printer("Klipper", moonraker_url="http://192.168.10.5:7125")
        _webcams(
            monkeypatch,
            _webcam_list(
                {"uid": "other", "name": "Other", "snapshot_url": "/snap"},
                {"uid": "off", "name": "Off", "enabled": False, "snapshot_url": "/s"},
                {"uid": "blank", "name": "Blank"},
            ),
        )

        with pytest.raises(OperationError) as refused:
            await cameras.prepare_source(
                db_session,
                admin,
                printer.id,
                _source(CameraKind.MOONRAKER_WEBCAM, webcam_id="upper"),
            )

        assert _code(refused) == "camera_webcam_not_found"

    @pytest.mark.asyncio
    async def test_imports_a_stream_only_webcam(
        self, db_session: Session, admin, make_printer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = make_printer("Klipper", moonraker_url="http://192.168.10.5:7125")
        _webcams(
            monkeypatch,
            _webcam_list(
                {"uid": "upper", "name": "Top", "stream_url": "/webcam/?action=stream"}
            ),
        )

        source, _ = await cameras.prepare_source(
            db_session,
            admin,
            printer.id,
            _source(CameraKind.MOONRAKER_WEBCAM, webcam_id="upper"),
        )

        assert source.url is None
        assert source.stream_url == "http://192.168.10.5:7125/webcam/?action=stream"

    @pytest.mark.parametrize(
        "reply",
        [
            httpx.Response(500),
            httpx.Response(200, stream=_Body(b"not json")),
            httpx.Response(200, stream=_Body(b'{"result": {"webcams": "none"}}')),
            httpx.Response(200, stream=_Body(b"{}")),
        ],
        ids=["server-error", "not-json", "invalid-shape", "no-result"],
    )
    @pytest.mark.asyncio
    async def test_reports_an_unreadable_webcam_list(
        self,
        db_session: Session,
        admin,
        make_printer,
        monkeypatch: pytest.MonkeyPatch,
        reply: httpx.Response,
    ) -> None:
        printer = make_printer("Klipper", moonraker_url="http://192.168.10.5:7125")
        _webcams(monkeypatch, reply)

        with pytest.raises(CameraUnavailable):
            await cameras.advertise(db_session, admin, printer.id)


class TestCreate:
    def test_refuses_a_source_prepared_for_an_older_printer_version(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        payload = CameraCreate(
            name="Bed", kind=CameraKind.HTTP_SNAPSHOT, url=SecretStr(SNAPSHOT)
        )
        source = CameraSource(CameraKind.HTTP_SNAPSHOT, url=SNAPSHOT)

        with pytest.raises(OperationError) as refused:
            cameras.create(
                db_session, admin, printer.id, payload, source, printer.edit_version - 1
            )

        assert _code(refused) == "camera_printer_config_changed"
        assert db_session.exec(select(PrinterCamera)).all() == []

    def test_refuses_a_disabled_primary_camera(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")

        with pytest.raises(OperationError) as refused:
            _add_camera(db_session, admin, printer, enabled=False, is_primary=True)

        assert _code(refused) == "camera_primary_disabled"


class TestEdit:
    def test_refuses_to_change_a_chamber_source(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Bambu", provider=PrinterProvider.BAMBU_LAN)
        payload = CameraCreate(name="Chamber", kind=CameraKind.BAMBU_CHAMBER)
        source = CameraSource(CameraKind.BAMBU_CHAMBER)
        camera = cameras.create(
            db_session, admin, printer.id, payload, source, printer.edit_version
        )

        with pytest.raises(OperationError) as refused:
            cameras.edit(
                db_session,
                admin,
                printer.id,
                camera.id,
                CameraUpdate(transcode=CameraTranscode.MJPEG),
            )

        assert _code(refused) == "camera_provider_source_fixed"

    def test_requires_a_url_when_clearing_it(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        camera = _add_camera(db_session, admin, printer)

        with pytest.raises(OperationError) as refused:
            cameras.edit(
                db_session, admin, printer.id, camera.id, CameraUpdate(url=None)
            )

        assert _code(refused) == "camera_source_required"

    def test_replaces_the_camera_connection(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        camera = _add_camera(db_session, admin, printer)
        before = db_session.get(PrinterCamera, camera.id)
        assert before is not None
        version = before.config_version
        credential = CameraCredential(
            mode=CameraHttpAuth.DIGEST,
            username=SecretStr("camera"),
            password=SecretStr("pw"),
        )

        updated = cameras.edit(
            db_session,
            admin,
            printer.id,
            camera.id,
            CameraUpdate(
                url=SecretStr("http://192.168.10.9/image"),
                credential=credential,
                transcode=CameraTranscode.NONE,
                hardware=CameraHardware.NONE,
            ),
        )

        stored = db_session.get(PrinterCamera, camera.id)
        assert stored is not None
        assert updated.has_credential
        assert stored.url == "http://192.168.10.9/image"
        assert stored.config_version != version

    def test_disabling_a_camera_retires_it_as_primary(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        camera = _add_camera(db_session, admin, printer, is_primary=True)

        updated = cameras.edit(
            db_session, admin, printer.id, camera.id, CameraUpdate(enabled=False)
        )

        assert (updated.enabled, updated.is_primary) == (False, False)


class TestCaptureTarget:
    def test_refuses_a_disabled_camera_outside_a_test(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        camera = _add_camera(db_session, admin, printer, enabled=False)

        with pytest.raises(OperationError) as refused:
            cameras.capture_target(db_session, admin, printer.id, camera.id)

        assert _code(refused) == "camera_disabled"

    def test_tests_a_disabled_camera(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")
        camera = _add_camera(db_session, admin, printer, enabled=False)

        target = cameras.capture_target(
            db_session, admin, printer.id, camera.id, test=True
        )

        assert target.source.url == SNAPSHOT


class TestPhotoOnFinish:
    def test_is_on_for_a_new_printer(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")

        assert cameras.catalog(db_session, admin, printer.id).photo_on_finish is True

    def test_a_camera_manager_turns_it_off(
        self,
        db_session: Session,
        admin,
        make_printer,
        make_user,
        grant_camera_role,
        make_printer_camera,
    ) -> None:
        printer = make_printer("Camera printer")
        make_printer_camera(printer.id)
        manager = make_user("camera-manager")
        grant_camera_role(manager, printer, CameraRole.MANAGE)

        cameras.set_photo_on_finish(db_session, manager, printer.id, False)

        db_session.refresh(printer)
        assert cameras.photographs_finish(db_session, printer) is False
        assert cameras.catalog(db_session, admin, printer.id).photo_on_finish is False

    def test_a_viewer_cannot_change_it(
        self, db_session: Session, make_printer, make_user, grant_camera_role
    ) -> None:
        printer = make_printer("Camera printer")
        viewer = make_user("camera-viewer")
        grant_camera_role(viewer, printer, CameraRole.VIEW)

        with pytest.raises(OperationError) as refused:
            cameras.set_photo_on_finish(db_session, viewer, printer.id, False)

        assert _code(refused) == "camera_permission_denied"

    def test_an_installation_without_camera_sources_takes_no_photos(
        self,
        db_session: Session,
        make_printer,
        make_printer_camera,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = make_printer("Camera printer")
        make_printer_camera(printer.id)
        monkeypatch.setitem(_overlay, "camera_allowed_networks", "")

        assert cameras.photographs_finish(db_session, printer) is False


class TestPermissions:
    def test_lists_grants_by_user(
        self, db_session: Session, admin, make_printer, make_user
    ) -> None:
        printer = make_printer("Camera printer")
        viewer = make_user("camera-viewer")
        cameras.set_permission(
            db_session, admin, printer.id, viewer.id, CameraRole.VIEW
        )
        cameras.set_permission(
            db_session, admin, printer.id, viewer.id, CameraRole.MANAGE
        )

        grants = cameras.list_permissions(db_session, admin, printer.id)

        assert [(grant.user_id, grant.role) for grant in grants] == [
            (viewer.id, CameraRole.MANAGE)
        ]

    def test_refuses_a_grant_for_a_missing_user(
        self, db_session: Session, admin, make_printer
    ) -> None:
        printer = make_printer("Camera printer")

        with pytest.raises(OperationError) as refused:
            cameras.set_permission(
                db_session, admin, printer.id, 999_999, CameraRole.VIEW
            )

        assert _code(refused) == "user_not_found"

    def test_refuses_a_grant_for_a_superuser(
        self, db_session: Session, admin, make_printer, make_user
    ) -> None:
        printer = make_printer("Camera printer")
        other = make_user("other-admin", superuser=True)

        with pytest.raises(OperationError) as refused:
            cameras.set_permission(
                db_session, admin, printer.id, other.id, CameraRole.VIEW
            )

        assert _code(refused) == "camera_superuser_implicit"

    def test_refuses_configuration_by_a_regular_user(
        self, db_session: Session, make_printer, make_user
    ) -> None:
        printer = make_printer("Camera printer")

        with pytest.raises(OperationError) as refused:
            cameras.list_permissions(db_session, make_user("regular"), printer.id)

        assert _code(refused) == "admin_required"
