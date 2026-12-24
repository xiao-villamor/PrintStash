"""Sends generated requests as one role and judges every answer.

Each request starts from the pristine vault, so a violation needs its own
request and nothing before it. A campaign that ran out of time is inconclusive:
it names the operations it did not reach and never counts as a pass.
"""

from __future__ import annotations

import json
import logging
import socket
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.session import override_session_factory
from tests.api_fuzz.generation import (
    Depth,
    Reach,
    Walk,
    WireRequest,
    drawn_requests,
    load_schema,
    operations,
    walked_requests,
)
from tests.api_fuzz.installation import Installation
from tests.api_fuzz.rules import LEFT_OUT, Exchange, Role, Rule, Rules

_MINIMISING_REQUESTS = 40
_REACH = {
    Role.ANONYMOUS: Reach.NOTHING,
    Role.VIEWER: Reach.SOME,
    Role.OPERATOR: Reach.SOME,
    Role.ADMINISTRATOR: Reach.EVERYTHING,
}


class Verdict(StrEnum):
    CLEAN = "clean"
    VIOLATED = "violated"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class Finding:
    """The smallest request known to break a rule, as stored for a replay."""

    rule: Rule
    detail: str
    role: Role
    request: WireRequest

    def to_json(self) -> str:
        return json.dumps(
            {"role": self.role, "request": json.loads(self.request.to_json())}
        )


@dataclass
class Report:
    seed: int
    findings: list[Finding] = field(default_factory=list)
    requests: int = 0
    attempted: set[str] = field(default_factory=set)
    accepted_roles: dict[str, set[Role]] = field(default_factory=dict)
    unreached: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> set[str]:
        return set(self.accepted_roles)

    def record(self, operation: str, status: int, role: Role) -> None:
        self.requests += 1
        self.attempted.add(operation)
        if 200 <= status < 300:
            self.accepted_roles.setdefault(operation, set()).add(role)

    @property
    def verdict(self) -> Verdict:
        if self.findings:
            return Verdict.VIOLATED
        if self.unreached or not self.attempted:
            return Verdict.INCONCLUSIVE
        return Verdict.CLEAN

    def __str__(self) -> str:
        lines = [f"{self.verdict}: {self.requests} requests, seed {self.seed}"]
        lines.append(
            f"{len(self.attempted)} operations attempted, {len(self.accepted)} accepted"
        )
        if refused := self.attempted - self.accepted:
            lines.append(
                "insufficient evidence of acceptance: " + ", ".join(sorted(refused))
            )
        for finding in self.findings:
            lines.append(
                f"\n{finding.request.operation} as {finding.role} {finding.rule}: "
                f"{finding.detail}\n  PRINTSTASH_API_FUZZ_REQUEST='{finding.to_json()}'"
            )
        if self.unreached:
            lines.append(
                f"\nout of time before {len(self.unreached)} operations completed: "
                + ", ".join(self.unreached)
            )
        return "\n".join(lines)


class Network:
    """The outside world as an installation without one sees it."""

    def __init__(self) -> None:
        self.attempts = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*_args: object, **_kwargs: object) -> Any:
            self.attempts += 1
            raise ConnectionRefusedError("no host answers in a campaign")

        def resolve(*_args: object, **_kwargs: object) -> Any:
            self.attempts += 1
            raise socket.gaierror(socket.EAI_NONAME, "no name resolves in a campaign")

        for name in ("connect", "connect_ex", "sendto"):
            monkeypatch.setattr(socket.socket, name, refuse)
        monkeypatch.setattr(socket, "getaddrinfo", resolve)


class _LastError(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.error: BaseException | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if record.exc_info:
            self.error = record.exc_info[1]


class Campaign:
    def __init__(
        self,
        app: FastAPI,
        installation: Installation,
        network: Network,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._installation = installation
        self._network = network
        self._clock = clock
        self._rules = Rules(app)
        document = app.openapi()
        self._operations = operations(load_schema(document, known_rows=0.6))
        self._walked = operations(load_schema(document, known_rows=1.0))

    def labels(self) -> list[str]:
        return [label for label in self._operations if label not in LEFT_OUT]

    def explore(
        self,
        roles: Sequence[Role],
        labels: Iterable[str],
        *,
        seed: int,
        depth: Depth,
        seconds: float,
    ) -> Report:
        """Send each operation's requests until *seconds* pass.

        Every role sends its walk; the first of *roles* sends the drawn ones.
        """
        report = Report(seed)
        deadline = self._clock() + seconds
        pending = list(labels)
        with self._client() as client:
            while pending:
                for role, request in self._requests(roles, pending[0], seed, depth):
                    if self._clock() >= deadline:
                        report.unreached = pending
                        return report
                    self._judge(client, role, request, report)
                pending.pop(0)
        return report

    def _requests(
        self, roles: Sequence[Role], label: str, seed: int, depth: Depth
    ) -> Iterator[tuple[Role, WireRequest]]:
        walk = Walk(self._walked[label], campaign_seed=seed)
        for role in roles:
            for request in walked_requests(walk, _REACH[role]):
                yield role, request
        for request in drawn_requests(
            self._operations[label], campaign_seed=seed, depth=depth
        ):
            yield roles[0], request

    def replay(self, stored: str) -> Report:
        """Send one stored request again."""
        document = json.loads(stored)
        role, request = Role(document["role"]), WireRequest(**document["request"])
        with self._client() as client:
            response, violations = self._send(client, role, request)
        report = Report(
            seed=0,
            findings=[
                Finding(rule, detail, role, request)
                for rule, detail in violations.items()
            ],
        )
        report.record(request.operation, response.status_code, role)
        return report

    def _judge(
        self, client: TestClient, role: Role, request: WireRequest, report: Report
    ) -> None:
        response, violations = self._send(client, role, request)
        report.record(request.operation, response.status_code, role)
        for rule, detail in violations.items():
            known = {(f.rule, f.role, f.request.operation) for f in report.findings}
            if (rule, role, request.operation) in known:
                continue
            smallest = self._smallest(client, role, request, rule, detail)
            report.findings.append(Finding(rule, detail, role, smallest))

    def _send(
        self,
        client: TestClient,
        role: Role,
        request: WireRequest,
    ) -> tuple[httpx2.Response, dict[Rule, str]]:
        self._installation.restore()
        attempts = self._network.attempts
        failure = _LastError()
        logger = logging.getLogger("app.main")
        logger.addHandler(failure)
        try:
            response = client.request(
                request.method,
                request.url,
                headers={
                    **request.headers,
                    **self._installation.identities[role].headers,
                },
                content=request.content,
                follow_redirects=False,
            )
        finally:
            logger.removeHandler(failure)
        exchange = Exchange(
            role=role,
            user_id=self._installation.identities[role].user_id,
            operation=self._operations[request.operation],
            response=response,
            changes=self._installation.changes(),
            error=failure.error,
            reached_for_network=self._network.attempts > attempts,
        )
        violations: dict[Rule, str] = {}
        for violation in self._rules.violations(exchange):
            violations.setdefault(violation.rule, violation.detail)
        return response, violations

    def _smallest(
        self,
        client: TestClient,
        role: Role,
        request: WireRequest,
        rule: Rule,
        detail: str,
    ) -> WireRequest:
        """Drop parts of the request while it keeps breaking the rule the same way."""
        remaining = _MINIMISING_REQUESTS
        reduced = True
        while reduced:
            reduced = False
            for candidate in _smaller(request):
                if remaining == 0:
                    return request
                remaining -= 1
                if self._send(client, role, candidate)[1].get(rule) == detail:
                    request, reduced = candidate, True
                    break
        return request

    @contextmanager
    def _client(self) -> Iterator[TestClient]:
        """One client for the campaign; the application's lifespan never starts."""

        async def application(scope: Any, receive: Any, send: Any) -> None:
            override_session_factory(self._installation.factory)
            if scope["type"] != "lifespan":
                await self._app(scope, receive, send)
                return
            while True:
                message = await receive()
                await send({"type": f"{message['type']}.complete"})
                if message["type"] == "lifespan.shutdown":
                    return

        with TestClient(application, raise_server_exceptions=False) as client:
            yield client
        self._installation.restore()


def _smaller(request: WireRequest) -> Iterator[WireRequest]:
    address = urlsplit(request.url)
    query = parse_qsl(address.query, keep_blank_values=True)
    for index in range(len(query)):
        rest = urlencode(query[:index] + query[index + 1 :])
        yield replace(request, url=address._replace(query=rest).geturl())
    for name in request.headers:
        if name.lower() != "content-type":
            kept = {k: v for k, v in request.headers.items() if k != name}
            yield replace(request, headers=kept)
    try:
        body = json.loads(request.content)
    except ValueError:
        return
    for smaller in _smaller_values(body):
        yield replace(request, body=json.dumps(smaller))


def _smaller_values(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        for name in value:
            yield {k: v for k, v in value.items() if k != name}
        for name, item in value.items():
            yield from ({**value, name: smaller} for smaller in _smaller_values(item))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield value[:index] + value[index + 1 :]
            for smaller in _smaller_values(item):
                yield [*value[:index], smaller, *value[index + 1 :]]
