"""The shipped nginx route streams image bodies into the real in-memory API.

A read-only request-body directory makes even transient nginx spooling fail.
"""

import io

import httpx
import pytest
from PIL import Image
from sqlmodel import select

from app.db.models import PassageVector
from app.db.session import get_session_factory, override_session_factory
from app.modules.search import configuration
from app.schemas.inference import SearchSettings
from tests import containers
from tests.factories import bearer, build_user
from tests.fakes.server import start_server
from tests.nginx import shipped_frontend

pytestmark = pytest.mark.slow


class TestSearchImageProxy:
    def test_streams_image_requests_without_disk(
        self, app, db_session, tmp_path, monkeypatch
    ):
        containers.require_docker("nginx image-query boundary")
        actor = build_user(db_session, superuser=True)
        configuration.update(db_session, SearchSettings(enabled=True))
        db_session.commit()
        factory = get_session_factory()

        async def configured_app(scope, receive, send):
            override_session_factory(factory)
            await app(scope, receive, send)

        upstream = start_server(configured_app)
        upstream_port = upstream.base_url.rsplit(":", 1)[1]
        body_directory = tmp_path / "body"
        body_directory.mkdir(mode=0o755)
        try:
            with (
                shipped_frontend(
                    f"http://127.0.0.1:{upstream_port}",
                    tmp_path,
                    client_body_temp_path="/query-body",
                    mounts=[(body_directory, "/query-body")],
                ) as origin,
                httpx.Client(base_url=origin, timeout=20, trust_env=False) as client,
            ):
                # Incompressible, valid 3-MiB image exceeds nginx's ordinary body buffer.
                import random

                encoded = io.BytesIO()
                Image.frombytes(
                    "RGB", (1024, 1024), random.Random(166).randbytes(3 * 1024**2)
                ).save(encoded, "PNG")
                raw = encoded.getvalue()
                assert len(raw) > 3_000_000
                import tempfile

                def no_spool(*args, **kwargs):
                    raise AssertionError("API query payload reached disk")

                for method in (
                    "TemporaryFile",
                    "SpooledTemporaryFile",
                    "NamedTemporaryFile",
                    "mkstemp",
                ):
                    monkeypatch.setattr(tempfile, method, no_spool)
                before = db_session.exec(select(PassageVector.id)).all()
                for multipart in (False, True):
                    content_type = "image/png"
                    content = raw
                    if multipart:
                        content_type = "multipart/form-data; boundary=search-memory"
                        content = (
                            b'--search-memory\r\nContent-Disposition: form-data; name="image"; filename="private.png"\r\nContent-Type: image/png\r\n\r\n'
                            + raw
                            + b"\r\n--search-memory--\r\n"
                        )
                    chunks = (
                        content[index : index + 32768]
                        for index in range(0, len(content), 32768)
                    )
                    response = client.post(
                        "/api/v1/search/image",
                        content=chunks,
                        headers={**bearer(actor), "Content-Type": content_type},
                    )
                    assert response.status_code == 200, response.text
                    assert response.headers["cache-control"] == "no-store"
                    assert response.json()["degraded"] == ["search_visual_unavailable"]
                assert list(body_directory.iterdir()) == []
                assert db_session.exec(select(PassageVector.id)).all() == before
        finally:
            upstream.stop()
