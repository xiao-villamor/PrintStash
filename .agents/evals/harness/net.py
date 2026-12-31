"""Only network path out of a sandbox: a CONNECT proxy on a Unix socket with a host allowlist."""

import asyncio
import sys

ALLOWED = {
    "api.anthropic.com",
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
}


async def pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


async def connect(reader, writer):
    line = (await reader.readline()).decode("latin1").split()
    while (await reader.readline()) not in (b"\r\n", b"\n", b""):
        pass
    host, _, port = line[1].rpartition(":") if len(line) > 1 else ("", "", "")
    if line[:1] != ["CONNECT"] or host not in ALLOWED or port != "443":
        writer.write(b"HTTP/1.1 403 Blocked by eval sandbox\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    try:
        up_reader, up_writer = await asyncio.open_connection(host, 443)
    except OSError:
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        writer.close()
        return
    writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
    await writer.drain()
    await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))


def quiet(handler):
    """A client that hangs up mid-request is normal here, not an error worth a traceback."""

    async def run(reader, writer):
        try:
            await handler(reader, writer)
        except ConnectionError:
            writer.close()

    return run


async def forward(reader, writer):
    up_reader, up_writer = await asyncio.open_unix_connection(sys.argv[2])
    await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))


async def main():
    if sys.argv[1] == "proxy":
        server = await asyncio.start_unix_server(quiet(connect), sys.argv[2])
    else:
        server = await asyncio.start_server(quiet(forward), "127.0.0.1", 3128)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
