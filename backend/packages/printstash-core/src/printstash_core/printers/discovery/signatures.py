"""Recognise a printer from one answer to an unauthenticated read.

Each function returns a sighting only for a known printer's answer. Anything else is
``None``, so a probe can say nothing about the other machines on a network.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace

from ..models import ProviderId
from .models import (
    DiscoveryMethod,
    PrinterSighting,
    http_address,
    json_object,
    label,
)

_PRUSALINK_REALM = re.compile(
    r'(?:Digest|ApiKey)\s[^\r\n]{0,200}?realm="(?:Printer API|PrusaLink)"',
    re.IGNORECASE,
)
_ULTIMAKER_FIELDS = frozenset({"bed", "heads", "status"})
_CREALITY_EVIDENCE = frozenset({"nozzleTemp", "bedTemp0", "printProgress", "state"})
_K2_MODELS = {
    "F008": "Creality K2 Plus",
    "F012": "Creality K2 Pro",
    "F021": "Creality K2",
}


@dataclass(frozen=True)
class Answer:
    """One bounded HTTP answer. It never leaves this package."""

    status: int
    headers: Mapping[str, str]
    body: bytes


def _by_address(
    provider: ProviderId,
    host: str,
    port: int,
    *,
    address: str | None = None,
    name: str | None = None,
    model: str | None = None,
) -> PrinterSighting:
    return PrinterSighting(
        provider_id=provider,
        method=DiscoveryMethod.NETWORK_PROBE,
        identity=f"{host}:{port}",
        host=host,
        port=port,
        address=http_address(host, port) if address is None else address,
        name=name,
        model=model,
    )


def _version_text(answer: Answer) -> str | None:
    document = json_object(answer.body) if answer.status == 200 else None
    text = None if document is None else document.get("text")
    return text if isinstance(text, str) else None


def prusalink(host: str, port: int, answer: Answer) -> PrinterSighting | None:
    """Read ``GET /api/version``: a login challenge that names the printer API."""
    challenge = answer.headers.get("www-authenticate")
    challenged = (
        answer.status == 401
        and challenge is not None
        and _PRUSALINK_REALM.match(challenge) is not None
    )
    text = _version_text(answer)
    if not challenged and (text is None or not text.startswith("PrusaLink")):
        return None
    return _by_address(ProviderId.PRUSALINK, host, port)


def octoprint_version(host: str, port: int, answer: Answer) -> PrinterSighting | None:
    """Read ``GET /api/version`` of an OctoPrint without access control.

    Moonraker answers the same request as ``OctoPrint (Moonraker ...)``.
    """
    text = _version_text(answer)
    if text is None or not text.startswith("OctoPrint") or "Moonraker" in text:
        return None
    return _by_address(ProviderId.OCTOPRINT, host, port)


def octoprint_appkeys(host: str, port: int, answer: Answer) -> PrinterSighting | None:
    """Read ``GET /plugin/appkeys/probe``, public by design and always empty."""
    if answer.status != 204 or answer.body:
        return None
    return _by_address(ProviderId.OCTOPRINT, host, port)


def moonraker(host: str, port: int, answer: Answer) -> PrinterSighting | None:
    """Read ``GET /server/info``, or Moonraker's own refusal to a stranger."""
    document = json_object(answer.body)
    if document is None:
        return None
    if answer.status == 200:
        result = document.get("result")
        known = (
            isinstance(result, dict)
            and isinstance(result.get("klippy_connected"), bool)
            and isinstance(result.get("components"), list)
        )
    else:
        error = document.get("error")
        known = (
            answer.status == 401
            and isinstance(error, dict)
            and error.get("code") == 401
            and error.get("message") == "Unauthorized"
        )
    return _by_address(ProviderId.MOONRAKER, host, port) if known else None


def moonraker_hostname(answer: Answer) -> str | None:
    """Read the machine name out of ``GET /printer/info``."""
    document = json_object(answer.body) if answer.status == 200 else None
    result = None if document is None else document.get("result")
    return label(result.get("hostname")) if isinstance(result, dict) else None


def ultimaker(host: str, port: int, answer: Answer) -> PrinterSighting | None:
    """Read ``GET /api/v1/printer``, which UltiMaker serves without a login."""
    document = json_object(answer.body) if answer.status == 200 else None
    if document is None or not _ULTIMAKER_FIELDS <= document.keys():
        return None
    if not isinstance(document["bed"], dict) or not isinstance(document["heads"], list):
        return None
    return _by_address(ProviderId.ULTIMAKER, host, port)


def creality(host: str, port: int, frame: str | bytes) -> PrinterSighting | None:
    """Read the status a stock Creality printer sends to whoever connects."""
    document = json_object(frame)
    if document is None or not _CREALITY_EVIDENCE & document.keys():
        return None
    model = label(document.get("model"))
    if model is None:
        return None
    return _by_address(
        ProviderId.CREALITY_LAN,
        host,
        port,
        address=f"ws://{host}:{port}",
        name=label(document.get("hostname")),
        model=model,
    )


def named_by_creality(
    found: PrinterSighting, stock: PrinterSighting | None
) -> PrinterSighting:
    """Name a Moonraker by the model code its Creality firmware sends beside it."""
    model = None if stock is None else _K2_MODELS.get(stock.model or "")
    if model is None:
        return found
    return replace(found, model=model, variant="creality_k2")
