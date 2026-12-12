"""The local Connect socket never retries commands that may have taken effect."""

import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import pytest_asyncio
from printstash_core.printers import ProviderError

from app.core.config import _overlay
from app.modules.printing.connect import transport

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def gateway_dir(monkeypatch):
    with TemporaryDirectory() as root:
        monkeypatch.setitem(_overlay, "connect_dir", root)
        yield Path(root)


class TestGateway:
    async def test_only_local_site_sockets_are_addressable(self, gateway_dir):
        async def handler(reader, writer):
            writer.close()

        path = gateway_dir / "farm.sock"
        server = await asyncio.start_unix_server(handler, path)
        async with server:
            (gateway_dir / "other.sock").symlink_to(path)
            (gateway_dir / "plain.sock").write_text("not a socket")
            assert transport.discover() == ["farm"]
            for name in ("other", "../farm", "plain"):
                with pytest.raises(ProviderError):
                    await transport.call(name, "status")

    @pytest.mark.parametrize(
        "reply",
        [
            b"malformed\n",
            b'{"ok":true,"data":[] }\n',
            b'{"ok":false,"error":"private-device-credential"}\n',
            b"",
        ],
    )
    async def test_untrusted_failure_cannot_disclose_data_or_release_start(
        self, reply, gateway_dir
    ):
        async def handler(reader, writer):
            await reader.readline()
            writer.write(reply)
            await writer.drain()
            writer.close()

        server = await asyncio.start_unix_server(handler, gateway_dir / "farm.sock")
        async with server:
            with pytest.raises(ProviderError) as error:
                await transport.call("farm", "start")
            assert error.value.code == "dispatch_outcome_unknown"
            assert "private" not in str(error.value)

    async def test_resumes_staging_but_never_replays_publish(
        self, gateway_dir, tmp_path
    ):
        path = tmp_path / "file.gcode"
        data = b"; layer\n" * 65000
        path.write_bytes(data)
        manifest = {
            "size": len(data),
            "name": path.name,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        stages, publishes, ready = [], [], []

        async def handler(reader, writer):
            try:
                stages.append(json.loads(await reader.readline()))
                offset = 0 if len(stages) == 1 else 12000
                writer.write(
                    json.dumps({"ok": True, "data": {"offset": offset}}).encode()
                    + b"\n"
                )
                await writer.drain()
                if not offset:
                    await reader.readexactly(12000)
                    return
                assert await reader.readexactly(len(data) - offset) == data[offset:]
                writer.write(b'{"ok":true,"data":{"staged":true}}\n')
                await writer.drain()
                publishes.append(json.loads(await reader.readline()))
            finally:
                writer.close()

        async def authorize():
            ready.append(True)

        server = await asyncio.start_unix_server(handler, gateway_dir / "farm.sock")
        async with server:
            with pytest.raises(ProviderError) as failure:
                await transport.publish("farm", manifest, path, authorize)
            assert failure.value.code == "connect_offline"
        assert stages == [{"op": "upload", **manifest}] * 2
        assert publishes == [{"op": "publish"}] and ready == [True]

    async def test_directory_must_be_private(self, gateway_dir):
        gateway_dir.chmod(0o750)
        with pytest.raises(ProviderError, match="connect_disabled"):
            transport.discover()

    async def test_directory_must_be_owned_by_the_service(
        self, gateway_dir, monkeypatch
    ):
        monkeypatch.setattr(
            transport.os, "geteuid", lambda: gateway_dir.stat().st_uid + 1
        )
        with pytest.raises(ProviderError, match="connect_disabled"):
            transport.discover()
