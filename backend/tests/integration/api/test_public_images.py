"""The picture of a Model for a reader without an account."""

from io import BytesIO

import pytest
from fastapi import HTTPException, Request
from PIL import Image
from sqlmodel import Session

from app.api.v1.shared_collections import model_image_response
from app.modules.library import model_covers
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_model, build_model_cover


@pytest.fixture
def visit() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": []})


class TestModelImageResponse:
    def test_shows_the_cover_of_the_model_small_without_storing_it(
        self, db_session: Session, local_storage, visit: Request
    ) -> None:
        photo = BytesIO()
        Image.new("RGB", (2400, 1200), "red").save(photo, "WEBP")
        model = build_model(db_session)
        cover = build_model_cover(db_session, model)
        backend = get_backend()
        backend.write_bytes(
            photo.getvalue(), backend.model_cover_key(model.id, cover.filename)
        )
        db_session.refresh(model)
        assert model_covers.content(model) == photo.getvalue()

        response = model_image_response(model, None, visit)

        with Image.open(BytesIO(response.body)) as shown:
            assert (shown.format, shown.width < 2400) == ("WEBP", True)
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"

    def test_a_model_without_a_picture_is_not_found(
        self, db_session: Session, visit: Request
    ) -> None:
        with pytest.raises(HTTPException) as refused:
            model_image_response(build_model(db_session), None, visit)

        assert (refused.value.status_code, refused.value.detail) == (404, "not_found")
