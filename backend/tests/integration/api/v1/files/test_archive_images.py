"""Deliver a sliced 3MF's published images from its original Artifact."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from PIL import Image

from app.db.models import DerivativeKind, DerivativeState, FileType
from app.modules.derivatives.producers import derive_mesh
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories.content import png
from tests.fixtures.three_mf_projects import build_sliced_project


@pytest.fixture
def publication(make_model, make_file):
    photo = png()
    stream = BytesIO(build_sliced_project(plate_numbers=(1,)))
    with ZipFile(stream, "a") as archive:
        archive.writestr("3D/3dmodel.model", "<model/>")
        archive.writestr("Auxiliaries/Model Pictures/cover.png", photo)
    content = stream.getvalue()
    key = "sliced-preview.3mf"
    get_backend().write_bytes(content, key)
    file = make_file(
        make_model("sliced-preview"),
        filename=key,
        path=key,
        ftype=FileType.THREE_MF,
        size_bytes=len(content),
        sha256=sha256(content).hexdigest(),
    )
    result = derive_mesh(file.id)
    assert result.kinds[DerivativeKind.METADATA] is DerivativeState.READY
    return f"/api/v1/files/{file.id}/archive-images", photo


class TestArchiveImage:
    def test_serves_the_original_image(self, client, auth_headers, publication):
        route, photo = publication
        response = client.get(f"{route}/0", headers=auth_headers)

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == photo

    def test_frames_an_embedded_photo_as_webp(self, client, auth_headers, publication):
        route, _ = publication
        response = client.get(f"{route}/0?framing=photo", headers=auth_headers)

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/webp"
        with Image.open(BytesIO(response.content)) as output:
            assert output.size == (8, 8)

    def test_refuses_an_unpublished_image_index(
        self, client, auth_headers, publication
    ):
        route, _ = publication
        response = client.get(f"{route}/1", headers=auth_headers)

        assert (response.status_code, response.json()["detail"]) == (
            404,
            "archive_image_not_found",
        )
