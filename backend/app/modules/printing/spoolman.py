"""Spoolman REST client.

Thin wrapper around the subset of the [Spoolman](https://github.com/Donkie/Spoolman)
REST API that PrintStash needs. Spoolman is the source of truth for spools,
filaments, and vendors; PrintStash *reads* inventory for display and *writes*
measured consumption back, never reimplementing the inventory itself.

The integration is optional and OFF by default (``SystemConfig.spoolman_enabled``):
every entry point is gated by the master switch, and all network failures are
translated to :class:`SpoolmanError` so a Spoolman outage degrades gracefully and
never blocks a print.

Reference: https://github.com/Donkie/Spoolman/blob/master/docs/openapi.json
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Dict, List, Optional

import httpx
from printstash_core.networking.http_address import require_http_address
from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
)
from sqlmodel import Session

from app.core.http_client import get_http_client
from app.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "SpoolmanClient",
    "SpoolmanError",
    "SpoolmanFailure",
    "get_spoolman_client",
    "require_spoolman_address",
]

# Default per-request timeout. Kept short so a slow/dead Spoolman never stalls a
# UI request or a print-completion handler for long.
DEFAULT_TIMEOUT_S = 10.0


class SpoolmanFailure(StrEnum):
    """Why a Spoolman request failed: a closed set the API and UI can branch on."""

    DISABLED = "disabled"
    NOT_CONFIGURED = "not_configured"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    TRANSPORT = "transport"
    HTTP = "http"
    MALFORMED_INVENTORY = "malformed_inventory"


class SpoolmanError(RuntimeError):
    """Raised when a Spoolman request fails.

    The message is for the server log and may quote Spoolman's response body.
    Anything shown to a user is built from ``code`` and ``http_status`` only.
    """

    def __init__(
        self,
        message: str,
        *,
        code: SpoolmanFailure,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status

    def public_detail(self) -> dict[str, Any]:
        """The failure without Spoolman's own text, which can echo URLs or keys."""
        return {
            "code": "spoolman_unavailable",
            "reason": self.code.value,
            "http_status": self.http_status,
        }


def _transport_failure(exc: httpx.HTTPError | httpx.InvalidURL) -> SpoolmanError:
    if isinstance(exc, httpx.TimeoutException):
        code = SpoolmanFailure.TIMEOUT
    elif isinstance(exc, httpx.ConnectError):
        code = SpoolmanFailure.UNREACHABLE
    else:
        code = SpoolmanFailure.TRANSPORT
    # httpx connect errors often stringify to "", so name the type for the log.
    detail = str(exc).strip() or exc.__class__.__name__
    return SpoolmanError(f"transport error: {detail}", code=code)


def require_spoolman_address(base_url: str) -> None:
    """Raise :class:`SpoolmanError` for an address no request can be sent to."""
    try:
        require_http_address(base_url)
    except httpx.InvalidURL as exc:
        raise _transport_failure(exc) from exc


def _http_failure(resp: httpx.Response) -> SpoolmanError:
    return SpoolmanError(
        f"spoolman {resp.status_code}: {resp.text[:200]}",
        code=SpoolmanFailure.HTTP,
        http_status=resp.status_code,
    )


def _require_utf8(value: str) -> str:
    value.encode("utf-8")
    return value


# Both IDs must fit the INTEGER columns in saved feeds and print plans.
# Enforce the PostgreSQL range on SQLite too so every selection can be saved.
_InventoryId = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
_InventoryAmount = Annotated[float, Field(strict=True, allow_inf_nan=False)]
_InventoryText = Annotated[StrictStr, AfterValidator(_require_utf8)]


class _InventoryVendor(BaseModel):
    name: _InventoryText | None = None


class _InventoryFilament(BaseModel):
    id: _InventoryId | None = None
    name: _InventoryText | None = None
    material: _InventoryText | None = None
    color_hex: _InventoryText | None = None
    price: _InventoryAmount | None = None
    weight: _InventoryAmount | None = None
    vendor: _InventoryVendor | None = None


class _InventorySpool(BaseModel):
    id: _InventoryId
    name: _InventoryText | None = None
    location: _InventoryText | None = None
    archived: StrictBool = False
    price: _InventoryAmount | None = None
    initial_weight: _InventoryAmount | None = None
    remaining_weight: _InventoryAmount | None = None
    used_weight: _InventoryAmount | None = None
    filament: _InventoryFilament | None = None


class SpoolmanClient:
    """Read/write client for a single Spoolman instance.

    Uses the process-wide pooled ``httpx.AsyncClient``. Auth is optional —
    Spoolman can run unauthenticated on a homelab LAN, or behind a reverse proxy
    that expects an API key / bearer token.
    """

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> Dict[str, str]:
        h: Dict[str, str] = {}
        if self.api_key:
            # Spoolman itself is keyless; a fronting proxy may expect a bearer
            # token. Send both common header shapes so either works.
            h["Authorization"] = f"Bearer {self.api_key}"
            h["X-Api-Key"] = self.api_key
        return h

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}/api/v1{path}"
        require_spoolman_address(self.base_url)
        client = get_http_client()
        try:
            resp = await client.request(
                method, url, headers=self._headers(), timeout=self.timeout, **kwargs
            )
        except httpx.HTTPError as exc:
            raise _transport_failure(exc) from exc
        if resp.status_code < 200 or resp.status_code >= 300:
            raise _http_failure(resp)
        try:
            data = resp.json()
        except ValueError:
            return {"raw": resp.text}
        if method == "GET" and path == "/spool" and isinstance(data, list):
            total = resp.headers.get("x-total-count")
            if isinstance(total, str) and total != str(len(data)):
                raise SpoolmanError(
                    "Spoolman inventory count does not match the response",
                    code=SpoolmanFailure.MALFORMED_INVENTORY,
                )
        return data

    # --- Read side ---------------------------------------------------------

    async def health_check(self) -> Dict[str, Any]:
        """Cheap reachability + version probe (Spoolman ``/info``)."""
        data = await self._request("GET", "/info")
        return data if isinstance(data, dict) else {"raw": data}

    async def list_vendors(self) -> List[Dict[str, Any]]:
        data = await self._request("GET", "/vendor")
        return data if isinstance(data, list) else []

    async def list_filaments(self) -> List[Dict[str, Any]]:
        data = await self._request("GET", "/filament")
        return data if isinstance(data, list) else []

    async def list_spools(
        self, *, include_archived: bool = False
    ) -> List[Dict[str, Any]]:
        params = {"allow_archived": "true" if include_archived else "false"}
        data = await self._request("GET", "/spool", params=params)
        if not isinstance(data, list):
            raise SpoolmanError(
                "Spoolman inventory is not an array",
                code=SpoolmanFailure.MALFORMED_INVENTORY,
            )
        inventory: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        # A partial inventory cannot establish absence or resolve an ambiguous ID.
        for raw in data:
            try:
                spool = _InventorySpool.model_validate(raw)
            except ValidationError:
                raise SpoolmanError(
                    "Spoolman inventory contains an invalid row",
                    code=SpoolmanFailure.MALFORMED_INVENTORY,
                ) from None
            if spool.id in seen_ids:
                raise SpoolmanError(
                    "Spoolman inventory contains a duplicate ID",
                    code=SpoolmanFailure.MALFORMED_INVENTORY,
                )
            seen_ids.add(spool.id)
            if include_archived or not spool.archived:
                inventory.append(raw)
        return inventory

    async def get_spool(self, spool_id: int) -> Dict[str, Any]:
        data = await self._request("GET", f"/spool/{spool_id}")
        return data if isinstance(data, dict) else {"raw": data}

    # --- Write side --------------------------------------------------------

    async def use_spool_weight(self, spool_id: int, used_g: float) -> Dict[str, Any]:
        """Decrement a spool's remaining weight by ``used_g`` grams.

        Spoolman performs the subtraction server-side (``PUT /spool/{id}/use``),
        so it stays the source of truth for remaining weight.
        """
        data = await self._request(
            "PUT",
            f"/spool/{spool_id}/use",
            json={"use_weight": used_g},
            follow_redirects=False,
        )
        return data if isinstance(data, dict) else {"raw": data}


def get_spoolman_client(session: Session) -> SpoolmanClient:
    """Build a client from persisted config, or raise ``not_configured``.

    Parallels ``printer_provider.get_provider_client``: callers gate on the
    master switch first, then construct here. Raises when no base URL is set so
    the master switch and connection config can never silently disagree.
    """
    # Imported here to avoid a circular import (runtime_config imports models
    # which import services indirectly during startup).
    from app.modules.administration import runtime_config

    config = runtime_config.spoolman_config(session)
    base_url = config.get("base_url")
    if not base_url:
        raise SpoolmanError(
            "Spoolman base URL is not configured",
            code=SpoolmanFailure.NOT_CONFIGURED,
        )
    return SpoolmanClient(base_url, config.get("api_key"))
