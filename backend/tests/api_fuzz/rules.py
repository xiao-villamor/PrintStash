"""What every answer of the API has to satisfy, whatever the request was."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx2
from fastapi import FastAPI
from fastapi.routing import APIRoute
from schemathesis import APIOperation

from tests.api_fuzz.installation import Changes, RowChange
from tests.api_fuzz.rows import HIDDEN


class Role(StrEnum):
    ANONYMOUS = "anonymous"
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"


class Rule(StrEnum):
    SERVER_ERROR = "answers with a server error"
    CONTRACT = "answers outside its published schema"
    REFUSED_CHANGE = "changes the vault although it refused"
    PERMISSION = "gives the role more than its permission"
    CONSISTENCY = "leaves the library inconsistent"


@dataclass(frozen=True)
class Violation:
    rule: Rule
    detail: str


@dataclass(frozen=True)
class Exchange:
    """One request's answer and what it left behind."""

    role: Role
    user_id: int | None
    operation: APIOperation
    response: httpx2.Response
    changes: Changes
    error: BaseException | None
    reached_for_network: bool


LEFT_OUT = {
    "POST /api/v1/system/restart": "stops the process that runs the campaign",
    "GET /api/v1/printers/{printer_id}/cameras/{camera_id}/live": (
        "an endless stream, which an in-process client never finishes reading"
    ),
}
"""Operations no campaign sends, each with its reason."""

PUBLIC_OPERATIONS = frozenset(
    {
        "GET /api/v1/auth/oidc/callback",
        "GET /api/v1/auth/oidc/login",
        "GET /api/v1/auth/providers",
        "GET /api/v1/health",
        "GET /api/v1/setup/status",
        "GET /api/v1/share/{token}",
        "GET /api/v1/storage/providers",
    }
)
"""Operations that answer a caller without credentials."""

_THROTTLE = "counts attempts before deciding, so a refusal has to be counted"
_WRITTEN_BY_REFUSALS = {
    "auth_admissions": _THROTTLE,
    "capacity_locks": "the row writers lock on, created by the first to need it",
}
"""Tables a refused request may write, each with its reason."""

_UNAVAILABLE = {
    "oidc_not_configured": "the vault has no single sign-on, and says so",
    "provider_not_configured": "the vault has no provider credentials, and says so",
    "provider_transport_error": "a stored address is malformed, so nothing is sent",
    "printer_inspection_unreachable": "a stored address is malformed, likewise",
    "printer_config_unavailable": "a stored address is malformed, likewise",
    "printer_unreachable": "a stored address is malformed, likewise",
    "printer_offline": "a stored address is malformed, likewise",
    "provider_error": "a stored address is malformed, likewise",
    "camera_unsafe_target": "a stored address is malformed, so no camera is asked",
}
"""Codes a 502, 503 or 504 may carry without a network attempt."""

_SHARED_TABLES = frozenset(
    {
        "collections",
        "collection_permissions",
        "documents",
        "files",
        "models",
        "multipart_models",
        "print_jobs",
        "printer_permissions",
        "printers",
        "system_config",
        "tags",
        "users",
    }
)
_GATEWAY_ANSWERS = frozenset({502, 503, 504})
_NAIVE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?")


class Rules:
    """The rules, with the guards the composed application declares."""

    def __init__(self, app: FastAPI) -> None:
        self._administrator_only = frozenset(_administrator_operations(app))

    def violations(self, exchange: Exchange) -> Iterator[Violation]:
        yield from _server_error(exchange)
        yield from _outside_contract(exchange)
        yield from _refused_change(exchange)
        yield from self._permission(exchange)
        yield from _inconsistent(exchange)

    def _permission(self, exchange: Exchange) -> Iterator[Violation]:
        if exchange.role is Role.ADMINISTRATOR:
            return
        label = exchange.operation.label
        accepted = exchange.response.status_code < 400
        if HIDDEN.lower().encode() in exchange.response.content.lower():
            yield Violation(Rule.PERMISSION, "shows a hidden row")
        if exchange.role is Role.ANONYMOUS:
            if accepted and label not in PUBLIC_OPERATIONS:
                yield Violation(Rule.PERMISSION, "accepts a caller without credentials")
            return
        if accepted and label in self._administrator_only:
            yield Violation(Rule.PERMISSION, "accepts someone who is no administrator")
        for change in exchange.changes.rows:
            if _hidden(change):
                yield Violation(
                    Rule.PERMISSION, f"writes a hidden row of {change.table}"
                )
            elif exchange.role is Role.VIEWER and _shared(change, exchange.user_id):
                yield Violation(Rule.PERMISSION, f"lets a viewer write {change.table}")


def _shared(change: RowChange, user_id: int | None) -> bool:
    """Whether the row is everyone's; an account is its owner's own."""
    row = change.after or change.before or {}
    own_account = change.table == "users" and row.get("id") == user_id
    return change.table in _SHARED_TABLES and not own_account


def _hidden(change: RowChange) -> bool:
    return change.before is not None and HIDDEN in json.dumps(
        change.before, default=str
    )


def _server_error(exchange: Exchange) -> Iterator[Violation]:
    status = exchange.response.status_code
    if status < 500:
        return
    if status in _GATEWAY_ANSWERS and (
        exchange.reached_for_network or _code(exchange.response) in _UNAVAILABLE
    ):
        return
    cause = exchange.error
    while isinstance(cause, BaseExceptionGroup):
        cause = cause.exceptions[0]
    reason = (
        f"{type(cause).__name__}: {str(cause).partition(chr(10))[0][:200]}"
        if cause is not None
        else exchange.response.text[:200]
    )
    yield Violation(Rule.SERVER_ERROR, f"{status} {reason}")


def _code(response: httpx2.Response) -> str | None:
    try:
        detail = response.json()["detail"]
        code = detail["code"] if isinstance(detail, dict) else detail
    except ValueError, KeyError, TypeError:
        return None
    return code if isinstance(code, str) else None


def _outside_contract(exchange: Exchange) -> Iterator[Violation]:
    """Judge accepted answers and the send route's explicit refusal contract."""
    response = exchange.response
    send_refusal = (
        response.status_code == 422
        and exchange.operation.label == "POST /api/v1/printers/{printer_id}/send"
    )
    if response.status_code >= 400 and not send_refusal:
        return
    published = exchange.operation.definition.raw["responses"]
    if str(response.status_code) not in published:
        yield Violation(Rule.CONTRACT, f"{response.status_code} is not published")
        return
    path = exchange.operation.path
    validate_original = (
        send_refusal
        or path == "/api/v1/documents"
        or path.startswith("/api/v1/documents/")
    )
    try:
        exchange.operation.validate_response(
            response if validate_original else _with_offsets(response)
        )
    except* AssertionError as failures:
        first: BaseException = failures
        while isinstance(first, BaseExceptionGroup):
            first = first.exceptions[0]
        detail = (
            "422 outside send schema"
            if send_refusal
            else " ".join(str(first).split())[:300]
        )
        yield Violation(Rule.CONTRACT, detail)


def _with_offsets(response: httpx2.Response) -> httpx2.Response:
    """The answer with the UTC offset its timestamps leave out.

    The document publishes them as ``date-time``, which requires an offset, and
    some legacy responses omit it. Group that finding across those responses.
    """
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response

    def complete(value: Any) -> Any:
        if isinstance(value, dict):
            return {name: complete(item) for name, item in value.items()}
        if isinstance(value, list):
            return [complete(item) for item in value]
        if isinstance(value, str) and _NAIVE_TIME.fullmatch(value):
            return f"{value}Z"
        return value

    try:
        body = response.json()
    except ValueError:
        return response
    completed = httpx2.Response(
        response.status_code,
        headers={"content-type": response.headers["content-type"]},
        content=json.dumps(complete(body)),
        request=response.request,
    )
    completed.elapsed = response.elapsed
    return completed


def _refused_change(exchange: Exchange) -> Iterator[Violation]:
    if not 400 <= exchange.response.status_code < 500:
        return
    rows = tuple(
        row for row in exchange.changes.rows if row.table not in _WRITTEN_BY_REFUSALS
    )
    left = Changes(rows, exchange.changes.files, exchange.changes.process)
    if left:
        yield Violation(
            Rule.REFUSED_CHANGE, f"{exchange.response.status_code} changed {left}"
        )


def _inconsistent(exchange: Exchange) -> Iterator[Violation]:
    if exchange.response.status_code < 400 and exchange.changes.stranded_collections:
        yield Violation(
            Rule.CONSISTENCY, "a live collection is inside one in the Trash"
        )


def _administrator_operations(app: FastAPI) -> Iterator[str]:
    for path, methods, dependant in _routes(app.routes):
        if "require_superuser" in _guards(dependant):
            yield from (f"{method} {path}" for method in methods)


def _routes(routes: Any) -> Iterator[tuple[str, set[str], Any]]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route.path, route.methods or set(), route.dependant
        elif hasattr(route, "effective_route_contexts"):
            for context in route.effective_route_contexts():
                if context.dependant is not None:
                    yield context.path, context.methods or set(), context.dependant


def _guards(dependant: Any) -> set[str]:
    names = {getattr(dependant.call, "__name__", "")}
    for dependency in dependant.dependencies:
        names |= _guards(dependency)
    return names
