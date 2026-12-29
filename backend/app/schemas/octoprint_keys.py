"""Asking OctoPrint for a key. No answer carries the key itself."""

from __future__ import annotations

from typing import Annotated

import httpx
from printstash_core.networking.http_address import require_http_address
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.modules.printing.octoprint_keys import KeyRequestState


def _octoprint_address(value: str) -> str:
    address = value.strip()
    try:
        require_http_address(address)
        url = httpx.URL(address)
    except httpx.InvalidURL as exc:
        raise ValueError("octoprint_url_invalid") from exc
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ValueError("octoprint_url_invalid")
    return address


class OctoPrintKeyTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: Annotated[str, AfterValidator(_octoprint_address)] = Field(max_length=512)


class OctoPrintKeySupport(BaseModel):
    supported: bool


class OctoPrintKeyRequestRead(BaseModel):
    id: str


class OctoPrintKeyDecision(BaseModel):
    state: KeyRequestState
