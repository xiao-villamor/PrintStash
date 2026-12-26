"""A toolpath committed between delivery reads is served with the normal limit."""

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.api.toolpath_response import toolpath_response
from app.core.config import _overlay
from app.db.models import DerivativeKind, FileType
from app.db.session import _set_sqlite_pragmas
from app.modules.storage.storage_backend.runtime import get_backend
from tests import factories


@pytest.fixture
def published_during_lookup(tmp_path):
    database_path = tmp_path / "publication.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    try:
        with Session(engine) as reader:
            file = factories.build_file(
                reader,
                factories.build_model(reader),
                filename="plate.bgcode",
                ftype=FileType.GCODE,
            )

            def respond(data):
                key = "_derivatives/concurrent-toolpath.gcode"
                get_backend().write_bytes(data, key)
                published = False

                def commit_after_lookup(
                    _connection, _cursor, statement, _parameters, _context, _many
                ):
                    nonlocal published
                    if (
                        published
                        or "artifact_derivatives.storage_key IS NOT NULL"
                        not in statement
                    ):
                        return
                    published = True
                    # The first SELECT has executed with no published output.
                    # Commit a real producer result through a second connection
                    # before the delivery service reads the current recipe row.
                    with Session(engine) as writer:
                        factories.build_derivative(
                            writer, file, DerivativeKind.TOOLPATH, storage_key=key
                        )

                event.listen(engine, "after_cursor_execute", commit_after_lookup)
                try:
                    return toolpath_response(reader, file)
                finally:
                    event.remove(engine, "after_cursor_execute", commit_after_lookup)
                    assert published

            yield respond
    finally:
        engine.dispose()


class TestConcurrentPublication:
    def test_serves_a_toolpath_published_during_the_lookup(
        self, published_during_lookup
    ):
        data = b"G1 X42 E1\n"
        response = published_during_lookup(data)
        assert (response.status_code, response.body) == (200, data)
        assert response.headers["cache-control"] == "private, no-store"

    def test_refuses_an_oversized_concurrent_publication(self, published_during_lookup):
        _overlay["toolpath_output_max_mb"] = 1
        with pytest.raises(HTTPException, match="toolpath_output_too_large") as raised:
            published_during_lookup(b"G1\n" * 400_000)
        assert raised.value.status_code == 413


@pytest.fixture
def large_ascii(make_model, make_file):
    data = b"G1 X42 E1\n" * 250_000
    file = make_file(make_model(), filename="plate.gcode", size_bytes=len(data))
    get_backend().write_bytes(data, file.path)
    return file, data


async def _deliver(response, send):
    async def receive():
        pytest.fail("ASGI 2.4 observes cancellation through send")

    await response(
        {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET"},
        receive,
        send,
    )


class TestToolpathResponse:
    @pytest.mark.asyncio
    async def test_streams_large_ascii_in_bounded_chunks(self, db_session, large_ascii):
        file, data = large_ascii
        chunks = []

        async def send(message):
            chunks.append(message.get("body", b""))

        response = toolpath_response(db_session, file)
        await _deliver(response, send)

        assert response.status_code == 200
        assert response.headers["content-length"] == str(len(data))
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
        assert response.headers["cache-control"] == "private, no-store"
        assert b"".join(chunks) == data
        assert max(map(len, chunks)) <= 1024 * 1024

    @pytest.mark.asyncio
    async def test_releases_staging_on_disconnect(
        self, db_session, large_ascii, monkeypatch
    ):
        import asyncio
        import tempfile

        file, _ = large_ascii
        temporary = tempfile.TemporaryFile()
        monkeypatch.setattr(tempfile, "TemporaryFile", lambda **kwargs: temporary)

        async def disconnect(message):
            if message.get("body"):
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await _deliver(toolpath_response(db_session, file), disconnect)

        assert temporary.closed
