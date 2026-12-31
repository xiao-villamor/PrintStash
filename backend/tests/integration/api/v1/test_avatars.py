"""A profile photo belongs to one account and is never a public upload."""

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session

from tests.factories import bearer, build_user

ME = "/api/v1/auth/me"
PHOTO = f"{ME}/avatar"


def picture(format: str, color: str = "green") -> bytes:
    buf = BytesIO()
    image = Image.new("RGB", (400, 200), color)
    image.paste("black", (0, 0, 95, 200))
    exif = Image.Exif()
    exif[270] = "private metadata"
    image.save(buf, format=format, exif=exif)
    return buf.getvalue()


def animated_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (10, 10), "green").save(
        buf, "PNG", save_all=True, append_images=[Image.new("RGB", (10, 10), "blue")]
    )
    return buf.getvalue()


@pytest.fixture
def uploaded(client: TestClient, db_session: Session):
    owner = build_user(db_session)
    headers = bearer(owner)
    assert client.get(ME, headers=headers).json()["avatar_version"] is None
    assert (
        client.put(PHOTO, headers=headers, files={"file": picture("JPEG")}).status_code
        == 204
    )
    version = client.get(ME, headers=headers).json()["avatar_version"]
    assert version
    return owner, version, f"/api/v1/auth/avatars/{owner.id}/{version}"


class TestProfilePhoto:
    def test_only_the_owner_can_edit(
        self, client: TestClient, db_session: Session, uploaded
    ):
        owner, _, url = uploaded
        member = bearer(build_user(db_session))
        files = {"file": picture("PNG")}
        assert client.put(PHOTO, files=files).status_code == 401
        assert (
            client.put(
                PHOTO, files=files, headers=bearer(owner, scope="read")
            ).status_code
            == 401
        )
        assert client.delete(PHOTO, headers=member).status_code == 204
        assert (
            client.delete(PHOTO, headers=bearer(owner, scope="read")).status_code == 401
        )
        assert client.get(url, headers=bearer(owner)).status_code == 200

    def test_only_owner_or_admin_can_read(
        self, client: TestClient, db_session: Session, uploaded
    ):
        owner, version, url = uploaded
        admin = bearer(build_user(db_session, superuser=True))
        member = bearer(build_user(db_session))
        assert client.get(url).status_code == 401
        assert client.get(url, headers=member).status_code == 404
        response = client.get(url, headers=bearer(owner))
        assert client.get(url, headers=admin).content == response.content
        users = client.get("/api/v1/admin/users", headers=admin).json()
        assert (
            next(u for u in users if u["id"] == owner.id)["avatar_version"] == version
        )

    def test_serves_a_centered_crop_without_metadata(
        self, client: TestClient, uploaded
    ):
        owner, _, url = uploaded
        headers = bearer(owner)
        response = client.get(url, headers=headers)
        assert response.headers["content-type"] == "image/webp"
        assert "no-store" in response.headers["cache-control"]
        with Image.open(BytesIO(response.content)) as saved:
            assert saved.size == (192, 192)
            assert not saved.getexif()
            assert saved.getchannel("G").getpixel((1, 96)) == pytest.approx(128, abs=5)

    def test_prior_versions_are_unavailable(self, client: TestClient, uploaded):
        owner, version, url = uploaded
        headers = bearer(owner)
        assert (
            client.put(
                PHOTO, headers=headers, files={"file": picture("WEBP", "red")}
            ).status_code
            == 204
        )
        assert client.get(url, headers=headers).status_code == 404
        newer = client.get(ME, headers=headers).json()["avatar_version"]
        assert newer and newer != version
        assert client.delete(PHOTO, headers=headers).status_code == 204
        assert client.get(ME, headers=headers).json()["avatar_version"] is None
        assert (
            client.get(
                f"/api/v1/auth/avatars/{owner.id}/{newer}", headers=headers
            ).status_code
            == 404
        )

    @pytest.mark.parametrize(
        ("data", "status"),
        [
            pytest.param(b"<svg/>", 422, id="disguised"),
            pytest.param(animated_png(), 422, id="animated"),
            pytest.param(picture("GIF"), 422, id="unsupported"),
            pytest.param(picture("PNG")[:70], 422, id="truncated"),
            pytest.param(bytes(5 * 1024 * 1024 + 1), 413, id="oversized"),
        ],
    )
    def test_rejected_upload_preserves_previous_photo(
        self, client: TestClient, db_session: Session, data: bytes, status: int
    ):
        headers = bearer(build_user(db_session))
        assert (
            client.put(
                PHOTO, headers=headers, files={"file": picture("PNG")}
            ).status_code
            == 204
        )
        before = client.get(ME, headers=headers).json()["avatar_version"]
        assert (
            client.put(
                PHOTO, headers=headers, files={"file": ("pic.jpg", data, "image/jpeg")}
            ).status_code
            == status
        )
        assert client.get(ME, headers=headers).json()["avatar_version"] == before
