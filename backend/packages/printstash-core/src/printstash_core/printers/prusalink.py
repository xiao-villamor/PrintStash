"""Framework-neutral PrusaLink HTTP provider client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Never
from urllib.parse import quote

import httpx

from ..filament import total_slicer_grams
from ..gcode.formats import classify_print_artifact, content_type_for_format
from ..networking.http_address import require_http_address
from .contracts import PrinterClient, SnapshotCallback
from .dialing import http_client
from .http_start import start_outcome_uncertain
from .models import (
    Capability,
    PrintArtifactFormat,
    PrinterConfig,
    PrinterSnapshot,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    PrusaLinkConfig,
    progress_fraction,
    remaining_minutes,
    telemetry_counter,
    telemetry_diameter,
    telemetry_number,
)

_MAX_SPEED_PERCENT = 999
_MAX_FOLDERS = 500


class PrusaLinkError(RuntimeError):
    def __init__(self, detail: str, *, code: str = "provider_transport_error") -> None:
        super().__init__(detail)
        self.code = code


PRUSALINK_CAPABILITIES = ProviderCapabilities(
    supported=frozenset(
        {
            Capability.START,
            Capability.PAUSE,
            Capability.RESUME,
            Capability.CANCEL,
            Capability.LIVE_STATUS,
            Capability.UPLOAD,
            Capability.LIST_FILES,
            Capability.DELETE_FILE,
            Capability.SERVER_INFO,
        }
    ),
    refuses_start_over_print=True,
    accepted_print_formats=frozenset(
        {PrintArtifactFormat.GCODE_TEXT, PrintArtifactFormat.BGCODE_BINARY}
    ),
    support_notes=(
        "Raw G-code controls and measured filament consumption are unavailable.",
    ),
)

HttpClientFactory = Callable[..., httpx.AsyncClient]


def _invalid_response() -> PrusaLinkError:
    return PrusaLinkError(
        "prusalink_invalid_response", code="provider_invalid_response"
    )


def _listing_text(item: Mapping[str, object], key: str) -> str | None:
    if key not in item:
        return None
    value = item[key]
    if key == "display_name" and value in (None, ""):
        return None
    if (
        not isinstance(value, str)
        or not value.strip().lstrip("/").strip()
        or "\0" in value
    ):
        raise _invalid_response()
    return value


def _inventory_document(response: httpx.Response) -> object:
    if response.status_code != 200:
        raise _invalid_response()
    try:
        return response.json()
    except ValueError as exc:
        raise _invalid_response() from exc


def _require_success(item: Mapping[str, object]) -> None:
    if "error" in item or item.get("ok") is False or item.get("success") is False:
        raise _invalid_response()


def _listing_kind(item: Mapping[str, object]) -> str | None:
    _require_success(item)
    kind = _listing_text(item, "type")
    return kind.upper() if kind else None


def _listing_entries(
    body: object, folder: str
) -> list[tuple[str, Mapping[str, object]]]:
    """What one folder holds, by path. A folder that lists its own content is read here."""
    if isinstance(body, dict):
        if _listing_kind(body) not in {None, "FOLDER"} or (
            "children" in body and "files" in body
        ):
            raise _invalid_response()
        body = body.get("children", body.get("files"))
    if not isinstance(body, list):
        raise _invalid_response()
    entries: list[tuple[str, Mapping[str, object]]] = []
    for item in body:
        if not isinstance(item, dict) or "files" in item:
            raise _invalid_response()
        is_folder = _listing_kind(item) == "FOLDER"
        path = _entry_path(item, folder, is_folder=is_folder)
        if "children" not in item:
            entries.append((path, item))
        elif is_folder:
            entries += _listing_entries(item, path)
        else:
            raise _invalid_response()
    return entries


def _entry_path(item: Mapping[str, object], folder: str, *, is_folder: bool) -> str:
    """The path that reaches an entry, and that a job of it reports.

    Buddy firmware reports a job's folder by its short name and its file by the long one.
    """
    display_name = _listing_text(item, "display_name")
    name = _listing_text(item, "name") or display_name
    path = _listing_text(item, "path")
    if path is not None:
        return path
    if name is None:
        raise _invalid_response()
    if display_name is not None and "/" not in display_name and not is_folder:
        name = display_name
    return f"{folder}/{name}" if folder else name


def _slicer_grams(meta: object) -> float | None:
    if not isinstance(meta, dict):
        return None
    if "filament used [g]" in meta:
        return total_slicer_grams([telemetry_number(meta["filament used [g]"])])
    values = meta.get("filament used [g] per tool")
    if not isinstance(values, list):
        return None
    return total_slicer_grams(telemetry_number(value) for value in values)


def _run_id(value: object) -> str | None:
    """PrusaLink's numeric job ID as text; anything else is no ID."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None


def _matching_job(status: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
    embedded = status.get("job")
    inline = embedded if isinstance(embedded, dict) else {}
    nested = reply.get("job")
    job = nested if isinstance(nested, dict) else reply
    if not job:
        return inline
    run = _run_id(job.get("id"))
    current = _run_id(inline.get("id"))
    if current is None or run is None:
        return job
    if current != run:
        return inline
    if "time_remaining" in inline and "time_remaining" not in job:
        return {**job, "time_remaining": inline["time_remaining"]}
    return job


def _display_name(value: object) -> str | None:
    if (
        isinstance(value, str)
        and value.strip()
        and len(value) <= 512
        and value.isprintable()
    ):
        return value
    return None


def _job_filename(file: Mapping[str, Any]) -> str | None:
    """The printed file as a listing names it: its folder on the storage, then itself.

    ``name`` is an 8.3 name in Buddy firmware, which no upload of PrintStash has.
    ``path`` is the folder there, and the whole path on a Raspberry Pi.
    """
    name = file.get("name")
    shown = _display_name(file.get("display_name"))
    if shown is None or "/" in shown:
        shown = name
    if not isinstance(shown, str) or not shown:
        return None
    path = file.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        return shown
    folders = PurePosixPath(path).parts[2:]
    if folders and folders[-1] in (name, shown):
        folders = folders[:-1]
    return "/".join((*folders, shown))


class _ReplayableFileStream(httpx.AsyncByteStream):
    """Bounded file stream that Digest authentication can replay safely."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def __aiter__(self) -> AsyncIterator[bytes]:
        file = await asyncio.to_thread(lambda: self.path.open("rb"))
        try:
            while chunk := await asyncio.to_thread(file.read, 1024 * 1024):
                yield chunk
        finally:
            await asyncio.to_thread(file.close)


class PrusaLinkClient:
    """Client for PrusaLink v1 using a typed core configuration."""

    capabilities = PRUSALINK_CAPABILITIES

    def __init__(
        self,
        config: PrusaLinkConfig,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self.auth_mode = config.auth_mode
        self.username = config.username
        self.password = config.password
        self.api_key = config.api_key
        self.timeout = timeout
        self.transport = transport
        self._http_client_factory = http_client_factory or http_client
        self._digest = httpx.DigestAuth(self.username or "", self.password or "")

    def _client(self) -> httpx.AsyncClient:
        headers: dict[str, str] = {"Accept": "application/json"}
        auth: httpx.Auth | None = None
        if self.auth_mode == "digest":
            auth = self._digest
        elif self.auth_mode == "api_key":
            headers["X-Api-Key"] = self.api_key or ""
        return self._http_client_factory(
            base_url=self.base_url,
            headers=headers,
            auth=auth,
            timeout=self.timeout,
            transport=self.transport,
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        starting: bool = False,
        allow_not_found: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            require_http_address(self.base_url)
            async with self._client() as client:
                response = await client.request(method, path, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            if starting and start_outcome_uncertain(exc):
                raise PrusaLinkError(
                    "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
                ) from exc
            if isinstance(exc, httpx.TimeoutException):
                raise PrusaLinkError(
                    "prusalink_timeout", code="provider_timeout"
                ) from exc
            raise PrusaLinkError(str(exc)) from exc
        if starting and start_outcome_uncertain(response):
            raise PrusaLinkError(
                "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
            )
        if response.status_code in {401, 403}:
            raise PrusaLinkError(
                "prusalink_authentication_failed",
                code="provider_authentication_failed",
            )
        if response.status_code == 404:
            if allow_not_found:
                return response
            raise PrusaLinkError(
                "prusalink_endpoint_not_supported",
                code="provider_endpoint_not_supported",
            )
        if response.status_code >= 400:
            raise PrusaLinkError(
                f"prusalink_http_{response.status_code}",
                code="provider_transport_error",
            )
        return response

    async def _request(
        self,
        method: str,
        path: str,
        *,
        starting: bool = False,
        allow_not_found: bool = False,
        content: httpx.AsyncByteStream | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        response = await self._send(
            method,
            path,
            starting=starting,
            allow_not_found=allow_not_found,
            content=content,
            headers=headers,
        )
        if response.status_code == 404:
            return {}
        if response.status_code == 204 or not response.content:
            return {} if method == "GET" else {"ok": True}
        try:
            return response.json()
        except ValueError as exc:
            if starting:
                raise PrusaLinkError(
                    "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
                ) from exc
            raise _invalid_response() from exc

    @staticmethod
    def _file_path(remote_filename: str) -> str:
        path = PurePosixPath(remote_filename.replace("\\", "/"))
        if (
            path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise PrusaLinkError("remote_filename_invalid", code="provider_error")
        return "/".join(quote(part, safe="") for part in path.parts)

    @staticmethod
    def _storage_name(path: object) -> str | None:
        if not isinstance(path, str):
            return None
        storage = PurePosixPath(path)
        if not storage.is_absolute() or len(storage.parts) != 2:
            return None
        name = storage.parts[1]
        if name in {"", ".", ".."}:
            return None
        return quote(name, safe="")

    async def _storage(
        self, *, writable: bool = False, prefer_writable: bool = False
    ) -> str:
        """Resolve the printer's advertised media root.

        Buddy firmware exposes ``/usb`` while Raspberry Pi PrusaLink commonly
        exposes ``/local`` or ``/sdcard``. Older releases without storage
        discovery keep the historical ``local`` fallback.
        """
        response = await self._send("GET", "/api/v1/storage", allow_not_found=True)
        if response.status_code in {404, 204}:
            return "local"
        body = _inventory_document(response)
        if not isinstance(body, dict):
            raise _invalid_response()
        _require_success(body)
        storage_list = body.get("storage_list")
        if not isinstance(storage_list, list):
            raise PrusaLinkError(
                "prusalink_storage_response_invalid",
                code="provider_invalid_response",
            )
        available: list[tuple[str, bool]] = []
        for item in storage_list:
            if not isinstance(item, Mapping) or item.get("available") is not True:
                continue
            name = self._storage_name(item.get("path"))
            if name is not None:
                available.append((name, item.get("read_only") is not True))
        if writable or prefer_writable:
            for name, is_writable in available:
                if is_writable:
                    return name
        if not writable and available:
            return available[0][0]
        raise PrusaLinkError(
            "prusalink_storage_unavailable", code="provider_storage_unavailable"
        )

    async def info(self) -> dict[str, Any]:
        status = await self._request("GET", "/api/v1/status")
        return {"result": {"provider": "prusalink", "status": status}}

    async def server_info(self) -> dict[str, Any]:
        return await self.info()

    async def server_config(self) -> dict[str, Any]:
        self._unsupported()

    async def printer_config(self) -> dict[str, Any]:
        self._unsupported()

    async def query_status(self) -> dict[str, Any]:
        status, job = await asyncio.gather(
            self._request("GET", "/api/v1/status"),
            self._request("GET", "/api/v1/job", allow_not_found=True),
        )
        if not isinstance(status, dict) or not isinstance(job, dict):
            raise _invalid_response()
        return {"result": {"status": self._normalize_status(status, job)}}

    async def query_snapshot(self) -> PrinterSnapshot:
        return PrinterSnapshot.from_legacy_payload(await self.query_status())

    @staticmethod
    def _normalize_status(
        status: dict[str, Any], job: dict[str, Any]
    ) -> dict[str, Any]:
        """Name the printer's state the way every provider does.

        ATTENTION and ERROR both wait for a person and can hide a print, so
        neither reads as a finished one. Prusa's own firmware reports a job in
        ATTENTION as paused.
        """
        raw_printer = status.get("printer")
        printer: dict[str, Any] = raw_printer if isinstance(raw_printer, dict) else {}
        job_data = _matching_job(status, job)
        raw_state = str(
            job_data.get("state")
            or printer.get("state")
            or status.get("state")
            or "idle"
        ).lower()
        state_map = {
            "idle": "standby",
            "operational": "standby",
            "ready": "standby",
            "busy": "printing",
            "printing": "printing",
            "paused": "paused",
            "finished": "complete",
            "complete": "complete",
            "stopped": "cancelled",
            "cancelled": "cancelled",
            "error": "attention",
        }
        raw_file = job_data.get("file")
        file_data: dict[str, Any] = raw_file if isinstance(raw_file, dict) else {}
        meta = file_data.get("meta")
        diameter = (
            telemetry_diameter(meta.get("nozzle_diameter"))
            if isinstance(meta, dict)
            else None
        )
        grams = _slicer_grams(meta)
        filename = _job_filename(file_data) or job_data.get("filename")
        short_filename = _display_name(file_data.get("name"))
        run_id = _run_id(job_data.get("id"))
        attention = (
            raw_state == "attention" or str(printer.get("state")).lower() == "attention"
        )
        if raw_state == "attention" and (filename or run_id):
            raw_state = "paused"
        state = state_map.get(raw_state, raw_state)
        seconds = job_data.get("time_remaining")
        elapsed = job_data.get("time_printing")
        if elapsed is None:
            elapsed = job_data.get("time_elapsed")
        duration = telemetry_number(elapsed)
        if duration is not None and not 0 <= duration < 2**31:
            duration = None
        progress_value = job_data.get("progress")
        if isinstance(progress_value, dict):
            progress_value = progress_value.get("completion")
        if progress_value is None:
            progress_value = job_data.get("progress_percent")
        progress = (
            1.0
            if raw_state in {"finished", "complete"}
            else progress_fraction(progress_value)
        )
        raw_telemetry = printer.get("telemetry")
        telemetry: dict[str, Any] = (
            raw_telemetry if isinstance(raw_telemetry, dict) else {}
        )
        raw_temp = telemetry.get("temp-bed") or telemetry.get("temp_bed")
        temp: dict[str, Any] = raw_temp if isinstance(raw_temp, dict) else {}
        raw_nozzle = telemetry.get("temp-nozzle") or telemetry.get("temp_nozzle")
        nozzle: dict[str, Any] = raw_nozzle if isinstance(raw_nozzle, dict) else {}
        bed_actual = printer.get("temp_bed", temp.get("actual"))
        bed_target = printer.get("target_bed", temp.get("target"))
        nozzle_actual = printer.get("temp_nozzle", nozzle.get("actual"))
        nozzle_target = printer.get("target_nozzle", nozzle.get("target"))
        speed = telemetry_counter(printer.get("speed"))
        flow = telemetry_counter(printer.get("flow"))
        return {
            "print_stats": {
                "state": state,
                "filename": filename,
                "short_filename": short_filename
                if short_filename != filename
                else None,
                "external_display_name": _display_name(file_data.get("display_name")),
                "external_nozzle_diameter": diameter,
                **({"slicer_filament_g": grams} if grams is not None else {}),
                "message": job_data.get("message") or status.get("message") or "",
                "print_duration": duration,
                "remaining_minutes": remaining_minutes(seconds)
                if state in {"printing", "paused"}
                else None,
                # Both PrusaLink implementations keep a per-run job ID in the
                # printer's EEPROM: it survives reboots and changes per run.
                "run_id": run_id,
            },
            "gcode_move": {
                "extrude_factor": flow / 100
                if flow is not None and 0 < flow <= 999
                else None,
                "speed_factor": speed / 100
                if speed is not None and speed <= _MAX_SPEED_PERCENT
                else None,
            },
            "virtual_sdcard": {
                "progress": progress,
                "file_size": telemetry_counter(file_data.get("size")),
            },
            "heater_bed": {"temperature": bed_actual, "target": bed_target},
            "extruder": {
                "temperature": nozzle_actual,
                "target": nozzle_target,
            },
            "prusalink": {
                "job_id": job_data.get("id"),
                "attention": attention,
                "time_remaining": seconds,
            },
        }

    async def list_files(self) -> list[Mapping[str, Any]]:
        """Read every folder of the storage, or fail without a partial answer.

        A listing names the folders in it and leaves out what they hold. Files keep
        the long name they were stored under, which is also what a job reports.
        """
        storage = await self._storage(prefer_writable=True)
        result: list[Mapping[str, Any]] = []
        folders = [""]
        for folder in folders:
            if len(folders) > _MAX_FOLDERS:
                raise _invalid_response()
            target = self._file_path(folder) if folder else ""
            response = await self._send("GET", f"/api/v1/files/{storage}/{target}")
            entries = _listing_entries(_inventory_document(response), folder)
            for path, item in entries:
                kind = _listing_kind(item)
                if kind == "FOLDER":
                    folders.append(path)
                    continue
                if kind == "FIRMWARE":
                    continue
                modified = item.get("m_timestamp")
                result.append(
                    {
                        "storage_root": storage,
                        "path": path,
                        "filename": _listing_text(item, "display_name")
                        or _listing_text(item, "name")
                        or path,
                        "size": item.get("size"),
                        "modified": modified
                        if modified is not None
                        else item.get("modified"),
                    }
                )
        return result

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        _, response = await self.upload_to_storage(local_path, remote_filename)
        return response

    async def upload_to_storage(
        self, local_path: Path, remote_filename: str
    ) -> tuple[str, dict[str, Any]]:
        """Return the destination used for this PUT alongside its native receipt."""
        target = self._file_path(remote_filename)
        storage = await self._storage(writable=True)
        artifact_format = await asyncio.to_thread(
            classify_print_artifact,
            local_path,
            filename=remote_filename,
        )
        body = await self._request(
            "PUT",
            f"/api/v1/files/{storage}/{target}",
            content=_ReplayableFileStream(local_path),
            headers={
                "Content-Type": content_type_for_format(artifact_format),
                "Content-Length": str(local_path.stat().st_size),
                "Overwrite": "?1",
                "Print-After-Upload": "?0",
            },
        )
        return storage, body if isinstance(body, dict) else {"ok": True}

    async def delete_file(
        self,
        remote_filename: str,
        *,
        expected_storage: str | None = None,
        before_delete: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        target = self._file_path(remote_filename)
        storage = await self._storage(writable=True)
        if expected_storage is not None and expected_storage != storage:
            raise PrusaLinkError(
                "prusalink_storage_changed", code="provider_storage_changed"
            )
        if before_delete is not None:
            before_delete()
        return await self._request("DELETE", f"/api/v1/files/{storage}/{target}")

    async def start(
        self,
        remote_filename: str,
        *,
        before_publish: Callable[[], Awaitable[None]] | None = None,
        expected_storage: str | None = None,
    ) -> dict[str, Any]:
        target = self._file_path(remote_filename)
        storage = await self._storage(prefer_writable=True)
        if expected_storage is not None and expected_storage != storage:
            raise PrusaLinkError(
                "prusalink_storage_changed", code="provider_storage_changed"
            )
        if before_publish is not None:
            await before_publish()
        return await self._request(
            "POST", f"/api/v1/files/{storage}/{target}", starting=True
        )

    async def _active_job_id(self) -> str:
        body = await self._request("GET", "/api/v1/job")
        job = body.get("job") if isinstance(body.get("job"), dict) else body
        job_id = job.get("id")
        if job_id is None:
            raise PrusaLinkError(
                "prusalink_no_active_job", code="provider_no_active_job"
            )
        return quote(str(job_id), safe="")

    async def pause(self) -> dict[str, Any]:
        return await self._request(
            "PUT", f"/api/v1/job/{await self._active_job_id()}/pause"
        )

    async def resume(self) -> dict[str, Any]:
        return await self._request(
            "PUT", f"/api/v1/job/{await self._active_job_id()}/resume"
        )

    async def cancel(self) -> dict[str, Any]:
        return await self._request(
            "DELETE", f"/api/v1/job/{await self._active_job_id()}"
        )

    async def run_gcode(self, script: str) -> dict[str, Any]:
        del script
        self._unsupported()

    async def emergency_stop(self) -> dict[str, Any]:
        self._unsupported()

    @staticmethod
    def _unsupported() -> Never:
        raise PrusaLinkError(
            "operation_not_supported_for_provider",
            code="operation_not_supported_for_provider",
        )

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        status = await self.query_status()
        await on_status(status.get("result", {}).get("status", {}))
        if stop_event is None:
            await asyncio.sleep(2.0)
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            return

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async def convert(status: dict[str, Any]) -> None:
            await on_snapshot(PrinterSnapshot.from_legacy_payload(status))

        await self.subscribe_status(convert, stop_event=stop_event)


class PrusaLinkFactory:
    provider_id = ProviderId.PRUSALINK
    capabilities = PRUSALINK_CAPABILITIES

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        self._timeout = timeout
        self._transport = transport
        self._http_client_factory = http_client_factory

    def build(self, config: PrinterConfig) -> PrinterClient:
        if not isinstance(config, PrusaLinkConfig):
            raise ProviderError(
                "provider_config_mismatch", code="provider_config_mismatch"
            )
        return PrusaLinkClient(
            config,
            timeout=self._timeout,
            transport=self._transport,
            http_client_factory=self._http_client_factory,
        )
