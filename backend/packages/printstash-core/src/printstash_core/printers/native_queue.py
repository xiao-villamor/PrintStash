"""One-shot LAN operations for explicitly enabled FDM printers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import contextmanager, suppress
from enum import StrEnum
from pathlib import Path
from uuid import UUID

import httpx
from websockets.exceptions import WebSocketException

from .creality_lan import (
    StartNotSent,
    control_print,
    creality_address,
    start_listed_file,
)
from .duet import DuetClient, duet_address
from .flashforge import FlashForgeClient
from .models import (
    CrealityLanConfig,
    DuetConfig,
    FlashForgeConfig,
    PrintCommandFailure,
    ProviderError,
    Raise3DConfig,
    StartRefusal,
    UltiMakerConfig,
)
from .monitoring import monitor_address, poll_transport
from .raise3d import Raise3DClient
from .ultimaker import UltiMakerClient

type NativeConfig = (
    CrealityLanConfig | DuetConfig | FlashForgeConfig | Raise3DConfig | UltiMakerConfig
)


_FLASHFORGE_START_S = 15
_FLASHFORGE_AT_REST = frozenset({"standby", "complete", "cancelled"})
_DUET_CONTROL_S = 10
_DUET_OPENING_S = 30
_DUET_DEADLINE_S = 90
_POLL_S = 0.5


class _Action(StrEnum):
    UPLOAD = "upload"
    START = "start"
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"


def _invalid() -> ProviderError:
    return ProviderError("invalid_native_reply", code="provider_invalid_response")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid()
    return result


def _rejected() -> ProviderError:
    return ProviderError("provider_command_rejected", code="provider_command_rejected")


def _body(reply: httpx.Response) -> dict[str, object]:
    value = reply.json(object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise _invalid()
    return value


def _validate(name: str) -> None:
    if not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,245}\.(?:gcode|gco|g)", name, re.I | re.ASCII
    ):
        raise ProviderError("invalid_remote_filename", code="invalid_remote_filename")


@contextmanager
def _guard() -> Generator[None]:
    try:
        yield
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        WebSocketException,
        OSError,
        ValueError,
        RecursionError,
    ):
        raise ProviderError(
            "native_request_failed", code="provider_transport_error"
        ) from None


async def _send(
    transport: httpx.AsyncBaseTransport, request: httpx.Request, expected: int = 200
) -> httpx.Response:
    request.extensions["timeout"] = httpx.Timeout(60, connect=5).as_dict()
    response = await transport.handle_async_request(request)
    try:
        if response.status_code != expected:
            raise _invalid()
        await response.aread()
        return response
    finally:
        await response.aclose()


async def _chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as stream:
        while chunk := await asyncio.to_thread(stream.read, 256 * 1024):
            yield chunk


async def _duet(
    config: DuetConfig,
    transport: httpx.AsyncBaseTransport,
    action: _Action,
    name: str,
    path: Path | None,
) -> None:
    origin = duet_address(config.base_url)
    client = DuetClient.from_config(config)
    controls = action in (_Action.PAUSE, _Action.RESUME, _Action.CANCEL)
    async with (
        asyncio.timeout(_DUET_OPENING_S if controls else None) as opening,
        client.command_session(transport) as key,
    ):
        headers = {"X-Session-Key": key}

        async def run(code: str) -> str:
            request = httpx.Request(
                "POST", origin.join("/machine/code"), headers=headers, content=code
            )
            return (await _send(transport, request)).text

        if path is not None:
            headers.update(
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(path.stat().st_size),
                }
            )
            await _send(
                transport,
                httpx.Request(
                    "PUT",
                    origin.join(f"/machine/file/0:/gcodes/{name}"),
                    headers=headers,
                    content=_chunks(path),
                ),
                201,
            )
            return
        if action is _Action.START:
            reply = await run(f'M32 "0:/gcodes/{name}"')
            if f"File 0:/gcodes/{name} selected for printing" not in reply:
                raise _invalid()
            return

        async def shown() -> tuple[str, str | None]:
            stats = (await client.read(transport, key))["print_stats"]
            return stats["state"], stats["filename"]

        before = await shown()
        opening.reschedule(None)
        await _control_duet(action, run, shown, before)


async def _control_duet(
    action: _Action,
    run: Callable[[str], Awaitable[str]],
    shown: Callable[[], Awaitable[tuple[str, str | None]]],
    before: tuple[str, str | None],
) -> None:
    """Send a control to the print that is shown, and confirm it by its state.

    The board only cancels a paused print, so a running one is paused first. A
    resume outside a pause could start a file that somebody selected. A code answers
    when its macro ends, and a pause waits for a macro of the print, so a print can
    still be on its way to the asked state when the time is up.
    """
    state, name = before
    allowed = {
        _Action.PAUSE: ("printing",),
        _Action.RESUME: ("paused",),
        _Action.CANCEL: ("printing", "paused"),
    }[action]
    if state not in allowed:
        raise _rejected()

    async def reading() -> tuple[str, str | None]:
        while True:
            with suppress(ProviderError, httpx.HTTPError):
                return await shown()
            await asyncio.sleep(_POLL_S)

    async def reach(wanted: str) -> None:
        async with asyncio.timeout(_DUET_CONTROL_S):
            while (now := await reading()) != (wanted, name):
                if now[0] not in ("printing", "paused") or now[1] != name:
                    raise _invalid()
                await asyncio.sleep(_POLL_S)

    async def ended() -> None:
        idle = False
        async with asyncio.timeout(_DUET_CONTROL_S):
            while (now := await reading()) != ("cancelled", name):
                if idle and now[0] == "standby":
                    return
                idle = now[0] == "standby"
                await asyncio.sleep(_POLL_S)

    try:
        async with asyncio.timeout(_DUET_DEADLINE_S):
            if action is _Action.RESUME:
                await run("M24")
                await reach("printing")
                return
            if state == "printing":
                await run("M25")
                await reach("paused")
            if action is _Action.CANCEL:
                await run("M0")
                await ended()
    except TimeoutError, httpx.TimeoutException:
        raise ProviderError(
            PrintCommandFailure.UNCONFIRMED, code=PrintCommandFailure.UNCONFIRMED
        ) from None


async def _raise3d_ready(
    client: Raise3DClient, transport: httpx.AsyncBaseTransport
) -> str:
    """Sign in and make sure that the printer can take a new job.

    It refuses one while it shows a finished print, until somebody closes that view.
    """
    try:
        token = await client.write_token(transport)
        status = await client.running_status(transport, token)
    except (ProviderError, httpx.HTTPError) as exc:
        raise StartNotSent(StartRefusal.NO_ANSWER) from exc
    if status in ("running", "paused", "busy"):
        raise StartNotSent(StartRefusal.BUSY)
    if status != "idle":
        raise StartNotSent(StartRefusal.NOT_READY)
    return token


async def _raise3d(
    config: Raise3DConfig,
    transport: httpx.AsyncBaseTransport,
    action: _Action,
    name: str,
    path: Path | None,
) -> None:
    origin = monitor_address(config.base_url, "raise3d")
    client = Raise3DClient.from_config(config)
    token = await (
        _raise3d_ready(client, transport)
        if action is _Action.START
        else client.write_token(transport)
    )
    params = {"token": token}
    if path is not None:
        with path.open("rb") as stream:
            files = [
                ("desc", (None, b'{"dir_path":"Local"}', "application/json")),
                ("file", (name, stream, "application/octet-stream")),
            ]
            response = await _send(
                transport,
                httpx.Request(
                    "POST",
                    origin.join("/v1/fileops/upload"),
                    params=params,
                    files=files,
                ),
            )
    else:
        starting = action == _Action.START
        endpoint = "/v1/job/newjob/set" if starting else "/v1/job/currentjob/set"
        payload = (
            {"file_path": f"Local/{name}"}
            if starting
            else {"operate": "stop" if action == _Action.CANCEL else action.value}
        )
        response = await _send(
            transport,
            httpx.Request("POST", origin.join(endpoint), params=params, json=payload),
        )
    status = _body(response).get("status")
    if type(status) is not int or status != 1:
        raise _invalid()


async def _flashforge(
    config: FlashForgeConfig,
    transport: httpx.AsyncBaseTransport,
    action: _Action,
    name: str,
    path: Path | None,
) -> None:
    origin = monitor_address(config.base_url, "flashforge")
    client = FlashForgeClient.from_config(config, transport=transport)
    auth = {"serialNumber": config.serial, "checkCode": config.check_code}
    if path is not None:
        headers = {
            **auth,
            "fileSize": str(path.stat().st_size),
            "printNow": "false",
            "levelingBeforePrint": "false",
        }
        with path.open("rb") as stream:
            response = await _send(
                transport,
                httpx.Request(
                    "POST",
                    origin.join("/uploadGcode"),
                    headers=headers,
                    files={"gcodeFile": (name, stream, "application/octet-stream")},
                ),
            )
    else:
        if (
            action is _Action.CANCEL
            and (await client.query_snapshot()).state in _FLASHFORGE_AT_REST
        ):
            raise _rejected()
        if action == _Action.START:
            endpoint = "/printGcode"
            data = {**auth, "fileName": name, "levelingBeforePrint": True}
        else:
            endpoint = "/control"
            args = {
                "jobID": "",
                "action": "continue" if action == _Action.RESUME else action.value,
            }
            data = {**auth, "payload": {"cmd": "jobCtl_cmd", "args": args}}
        response = await _send(
            transport, httpx.Request("POST", origin.join(endpoint), json=data)
        )
    code = _body(response).get("code")
    if type(code) is not int:
        raise _invalid()
    if code in {1, 2, 3, -1}:
        raise _rejected()
    if code != 0:
        raise _invalid()
    if action is _Action.UPLOAD:
        return
    if action is _Action.START:
        await _flashforge_printing(client, name)
        return
    reached = {
        _Action.PAUSE: {"paused"},
        _Action.RESUME: {"printing"},
        _Action.CANCEL: {"cancelled", "standby"},
    }[action]
    async with asyncio.timeout(10):
        while (await client.query_snapshot()).state not in reached:
            await asyncio.sleep(_POLL_S)


async def _flashforge_printing(client: FlashForgeClient, name: str) -> None:
    """Wait until an accepted start shows, because the printer can ignore one.

    A reading that fails is asked again: it says nothing about the start.
    """
    async with asyncio.timeout(_FLASHFORGE_START_S):
        while True:
            with suppress(ProviderError):
                snapshot = await client.query_snapshot()
                if snapshot.state == "printing" and snapshot.filename == name:
                    return
            await asyncio.sleep(_POLL_S)


_ULTIMAKER_CONTROLS = {
    _Action.PAUSE: (("pre_print", "printing"), "pause"),
    _Action.RESUME: (("paused",), "print"),
    _Action.CANCEL: (
        (
            "pre_print",
            "printing",
            "pausing",
            "paused",
            "resuming",
            "wait_user_action",
            "post_print",
        ),
        "abort",
    ),
}


async def _ultimaker(
    config: UltiMakerConfig,
    transport: httpx.AsyncBaseTransport,
    pairing: str,
    action: _Action,
    name: str,
    path: Path | None,
) -> None:
    origin = monitor_address(config.base_url, "ultimaker")
    user, sep, key = pairing.partition(":")
    if not (user and sep and key):
        raise ProviderError("pairing_required")
    async with httpx.AsyncClient(
        base_url=origin,
        auth=httpx.DigestAuth(user, key),
        transport=poll_transport(transport),
        trust_env=False,
        timeout=60,
    ) as client:
        if path is not None:
            with path.open("rb") as stream:
                reply = await client.post(
                    "/api/v1/print_job",
                    data={"jobname": name},
                    files={"file": (name, stream, "application/octet-stream")},
                )
            if reply.status_code != 201 or not isinstance(
                identifier := _body(reply).get("uuid"), str
            ):
                raise _invalid()
            UUID(identifier)
        else:
            allowed, target = _ULTIMAKER_CONTROLS[action]
            monitor = UltiMakerClient.from_config(config, transport=transport)
            if await monitor.job_state() not in allowed:
                raise _rejected()
            reply = await client.put("/api/v1/print_job/state", json={"target": target})
            if reply.status_code != 204:
                raise _invalid()


class NativeQueue:
    def __init__(
        self,
        config: NativeConfig,
        pairing: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self._pairing = pairing
        self._transport = transport

    @property
    def combined(self) -> bool:
        return isinstance(self.config, UltiMakerConfig)

    async def upload(self, path: Path, name: str) -> None:
        if self.combined:
            raise ProviderError(
                "operation_not_supported_for_provider",
                code="operation_not_supported_for_provider",
            )
        await self._write(_Action.UPLOAD, name, path)

    async def submit(self, path: Path, name: str) -> None:
        if not self.combined:
            raise ProviderError("unexpected_combined_start")
        await self._launch(name, path)

    async def start(self, name: str) -> None:
        if self.combined:
            raise ProviderError(
                "operation_not_supported_for_provider",
                code="operation_not_supported_for_provider",
            )
        await self._launch(name, None)

    async def _launch(self, name: str, path: Path | None) -> None:
        _validate(name)
        try:
            await self._write(_Action.START, name, path)
        except StartNotSent:
            raise
        except ProviderError as exc:
            if exc.code == "provider_command_rejected":
                raise
            raise ProviderError(
                "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
            ) from exc

    async def pause(self) -> None:
        await self._write(_Action.PAUSE)

    async def resume(self) -> None:
        await self._write(_Action.RESUME)

    async def cancel(self) -> None:
        await self._write(_Action.CANCEL)

    async def _write(
        self, action: _Action, name: str = "", path: Path | None = None
    ) -> None:
        if action in {_Action.START, _Action.UPLOAD}:
            _validate(name)
        with _guard():
            async with poll_transport(self._transport) as transport:
                match self.config:
                    case DuetConfig() as duet:
                        await _duet(duet, transport, action, name, path)
                    case Raise3DConfig() as raise3d:
                        await _raise3d(raise3d, transport, action, name, path)
                    case FlashForgeConfig() as flash:
                        await _flashforge(flash, transport, action, name, path)
                    case UltiMakerConfig() as um:
                        await _ultimaker(
                            um, transport, self._pairing, action, name, path
                        )
                    case CrealityLanConfig(base_url=url):
                        if path is not None:
                            origin = httpx.URL(creality_address(url)).copy_with(
                                scheme="http", port=None
                            )
                            with path.open("rb") as stream:
                                await _send(
                                    transport,
                                    httpx.Request(
                                        "POST",
                                        origin.join("/upload/" + name),
                                        files={"file": (name, stream)},
                                    ),
                                )
                        elif action == _Action.START:
                            await start_listed_file(url, name)
                        elif action == _Action.PAUSE:
                            await control_print(url, "pause")
                        elif action == _Action.RESUME:
                            await control_print(url, "resume")
                        elif action == _Action.CANCEL:
                            await control_print(url, "cancel")
