"""Requests for one operation, decided by its schema and a seed alone.

An operation's requests do not depend on the other operations or on any answer,
so running one operation again with the same seed sends the same requests.

There are two kinds. A **walk** visits every published field once: alone beside
the required ones, empty, and naming a trashed or a hidden row. **Drawn** requests
are random ones the schema accepts or refuses.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

import schemathesis
from hypothesis import HealthCheck, Phase, given, seed, settings
from hypothesis.errors import Unsatisfiable
from requests import Request
from schemathesis import APIOperation, BaseSchema, Case, GenerationMode
from schemathesis.core.result import Err

from tests.api_fuzz.rows import FOLDER_NAME, MALFORMED_ADDRESS, share_token

_IDENTIFIERS = {
    "session_id": ["upload-1", "upload-2", "upload-3", "upload-4"],
    "slot_id": ["slot-1", "slot-2", "slot-3", "slot-4"],
    "job_id": ["job-1", "job-2", "job-3", "job-4", "ingest-1", "ingest-3"],
    "run_id": ["1", "2", "missing"],
    "backup_id": ["1", "2", "missing"],
    "result_id": ["1", "2"],
    "token": [share_token(1), share_token(2), share_token(3)],
    "resource": ["models", "files", "collections", "printers", "documents"],
}
_ADDRESSES = [MALFORMED_ADDRESS, "http://[printer.invalid", "http://printer.invalid"]
_ADDRESS_NAMES = ("url", "host", "hostname", "address", "endpoint")
_FOLDERS = ["shared", "workshop", "/".join(["shared", *[FOLDER_NAME] * 6])]
_FOLDER_NAMES = ("collection", "path", "folder", "collection_path")
_VISIBLE, _HIDDEN, _UNREACHABLE_PRINTER, _TRASHED = 1, 2, 3, 4
_PAST_ANY_COLUMN = 2**63
_EXAMPLES: dict[str, Any] = {
    "date-time": "2030-01-01T00:00:00Z",
    "date": "2030-01-01",
    "boolean": True,
    "integer": 1,
    "number": 1,
    "string": "0",
}
_JSON = "application/json"
_VALUES_DRAWN = 6
_PRECONDITIONS = ("if-match", "x-printstash-edit-contract")
_CLIENT_HEADERS = ("user-agent", "x-schemathesis-testcaseid", "content-length")


@dataclass(frozen=True)
class WireRequest:
    """A request as it is sent, without the credentials of the role."""

    operation: str
    method: str
    url: str
    headers: dict[str, str]
    body: str

    @property
    def content(self) -> bytes:
        return self.body.encode("latin-1")

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


class Reach(StrEnum):
    """What the rows a walk names are to the role that sends it."""

    NOTHING = "nothing"
    SOME = "some"
    EVERYTHING = "everything"


@dataclass(frozen=True)
class Depth:
    """How many requests an operation gets beside its walk."""

    valid: int
    invalid: int


def load_schema(document: dict[str, Any], *, known_rows: float) -> BaseSchema:
    """The published document, with dictionaries that name rows of the vault.

    *known_rows* is the probability that an identifier names one of them.
    """
    dictionaries: dict[str, Any] = {
        "identifiers": {"values": [1, 2, 3, 4]},
        "addresses": {"values": _ADDRESSES},
        "folders": {"values": _FOLDERS},
        **{name: {"values": values} for name, values in _IDENTIFIERS.items()},
    }
    parameters: dict[str, Any] = {
        f"path.{name}": {"dictionary": name, "probability": known_rows}
        for name in _IDENTIFIERS
    }
    for name in sorted(_body_fields(document)):
        if _is_address(name):
            parameters[f"body.{name}"] = {"dictionary": "addresses", "probability": 0.5}
        elif name in _FOLDER_NAMES:
            parameters[f"body.{name}"] = {"dictionary": "folders", "probability": 0.5}
    for name in _FOLDER_NAMES:
        parameters[f"query.{name}"] = {"dictionary": "folders", "probability": 0.5}
    return schemathesis.openapi.from_dict(
        document,
        config=schemathesis.Config.from_dict(
            {
                "dictionaries": dictionaries,
                "parameters": parameters,
                "generation": {
                    "with-security-parameters": False,
                    "dictionaries": {
                        "integer": {
                            "dictionary": "identifiers",
                            "probability": known_rows,
                        }
                    },
                },
            }
        ),
    )


def _is_address(name: str) -> bool:
    return name.rpartition("_")[2] in _ADDRESS_NAMES


def _body_fields(document: dict[str, Any]) -> set[str]:
    return {
        name
        for schema in document["components"]["schemas"].values()
        for name in schema.get("properties", {})
    }


def operations(schema: BaseSchema) -> dict[str, APIOperation]:
    found: dict[str, APIOperation] = {}
    for result in schema.get_all_operations():
        if isinstance(result, Err):
            raise result.err()
        found[result.ok().label] = result.ok()
    return found


def drawn_requests(
    operation: APIOperation, *, campaign_seed: int, depth: Depth
) -> Iterator[WireRequest]:
    """Random requests the schema accepts, then ones it refuses."""
    for mode, count in (
        (GenerationMode.POSITIVE, depth.valid),
        (GenerationMode.NEGATIVE, depth.invalid),
    ):
        for index, case in enumerate(_cases(operation, mode, campaign_seed, count)):
            yield _as_sent(case, conditional=index % 4 == 3)


def walked_requests(walk: Walk, reach: Reach) -> Iterator[WireRequest]:
    """Each published field once, for a role that has *reach* over the rows."""
    yield walk.request()
    if reach is Reach.NOTHING:
        return
    row = _TRASHED if reach is Reach.EVERYTHING else _HIDDEN
    if walk.names_row:
        yield walk.request(row=row)
        if reach is Reach.EVERYTHING:
            yield walk.request(row=_PAST_ANY_COLUMN)
            if walk.names_printer:
                yield walk.request(row=_UNREACHABLE_PRINTER)
    yield from walk.references(row)
    if reach is Reach.EVERYTHING:
        yield from walk.fields()


class Walk:
    """One operation's smallest request, and the variations on it."""

    def __init__(self, operation: APIOperation, *, campaign_seed: int) -> None:
        cases = _cases(operation, GenerationMode.POSITIVE, campaign_seed, _VALUES_DRAWN)
        self._operation = operation
        self._document = operation.schema.raw_schema
        first = cases[0]
        raw = operation.definition.raw
        parameters = [self._resolve(p) for p in raw.get("parameters", [])]
        required = {p["name"] for p in parameters if p.get("required")}
        self._path = dict(first.path_parameters)
        self._path_rows = [
            p["name"]
            for p in parameters
            if p["in"] == "path" and self._resolve(p["schema"]).get("type") == "integer"
        ]
        self._headers = {
            name: value for name, value in first.headers.items() if name in required
        }
        self._query = {k: v for k, v in first.query.items() if k in required}
        self._folder_queries = [
            p["name"]
            for p in parameters
            if p["in"] == "query" and p["name"] in _FOLDER_NAMES
        ]
        self._optional_query = {
            name: value
            for case in reversed(cases)
            for name, value in case.query.items()
            if name not in required
        }
        self._media_type = first.media_type
        self._body: Any = first.body
        self._properties: dict[str, Any] = {}
        self._seen: dict[str, Any] = {}
        bodies = [case.body for case in cases if isinstance(case.body, dict)]
        if self._media_type == _JSON and bodies:
            content = self._resolve(raw["requestBody"])["content"]
            schema = self._object(content[_JSON]["schema"])
            self._properties = schema.get("properties", {})
            needed = schema.get("required", [])
            self._body = {k: v for k, v in bodies[0].items() if k in needed}
            for body in reversed(bodies):
                self._seen.update({k: v for k, v in body.items() if v is not None})

    @property
    def names_row(self) -> bool:
        return bool(self._path_rows)

    @property
    def names_printer(self) -> bool:
        return "printer_id" in self._path_rows

    def request(
        self,
        *,
        row: int = _VISIBLE,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> WireRequest:
        case = self._operation.Case(
            path_parameters={**self._path, **dict.fromkeys(self._path_rows, row)},
            headers=self._headers,
            query={**self._query, **(query or {})},
            body={**self._body, **body} if body else self._body,
            media_type=self._media_type,
        )
        return _as_sent(case, conditional=True)

    def references(self, row: int) -> Iterator[WireRequest]:
        """Each identifier in the body, naming *row*."""
        for name, declared in self._properties.items():
            if name.endswith("_id") and "integer" in self._types(declared):
                yield self.request(body={name: row})
            elif name.endswith("_ids"):
                yield self.request(body={name: [row]})

    def fields(self) -> Iterator[WireRequest]:
        """Each optional field alone, then every nullable one empty."""
        for name, value in self._optional_query.items():
            yield self.request(query={name: value})
        for name in self._folder_queries:
            yield self.request(query={name: _FOLDERS[-1]})
        switched_on = {
            name: True
            for name, declared in self._properties.items()
            if "boolean" in self._types(declared)
        }
        for name, declared in self._properties.items():
            if _is_address(name) and "string" in self._types(declared):
                for text in _ADDRESSES:
                    yield self.request(body={**switched_on, name: text})
            elif name not in self._body:
                value = self._seen.get(name, self._example(declared))
                if value is not None:
                    yield self.request(body={name: value})
        empty = {
            name: None
            for name, declared in self._properties.items()
            if "null" in self._types(declared)
        }
        if empty:
            yield self.request(body=empty)

    def _example(self, declared: dict[str, Any]) -> Any:
        """A value for a field no drawn request filled in."""
        declared = self._resolve(declared)
        for option in (declared, *declared.get("anyOf", [])):
            option = self._resolve(option)
            if "enum" in option:
                return option["enum"][0]
            for key in (option.get("format"), option.get("type")):
                if key in _EXAMPLES:
                    return _EXAMPLES[key]
        return None

    def _object(self, declared: dict[str, Any]) -> dict[str, Any]:
        """The object a body is, when it may also be absent."""
        declared = self._resolve(declared)
        options = [self._resolve(option) for option in declared.get("anyOf", [])]
        return next((o for o in options if "properties" in o), declared)

    def _types(self, declared: dict[str, Any]) -> set[str]:
        declared = self._resolve(declared)
        options = declared.get("anyOf") or declared.get("oneOf")
        if options:
            return set().union(*(self._types(option) for option in options))
        return {declared.get("type", "")}

    def _resolve(self, declared: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in declared:
            target: Any = self._document
            for key in declared["$ref"].removeprefix("#/").split("/"):
                target = target[key]
            declared = target
        return declared


def _cases(
    operation: APIOperation, mode: GenerationMode, campaign_seed: int, count: int
) -> list[Case]:
    if count == 0:
        return []
    name = f"{campaign_seed}:{mode.value}:{operation.label}"
    cases: list[Case] = []

    @seed(int.from_bytes(hashlib.sha256(name.encode()).digest()[:8]))
    @settings(
        max_examples=count,
        database=None,
        deadline=None,
        phases=[Phase.generate],
        suppress_health_check=[
            HealthCheck.data_too_large,
            HealthCheck.filter_too_much,
            HealthCheck.large_base_example,
            HealthCheck.too_slow,
        ],
    )
    @given(operation.as_strategy(generation_mode=mode))
    def collect(case: Case) -> None:
        cases.append(case)

    try:
        collect()
    except Unsatisfiable:
        if mode is GenerationMode.POSITIVE:
            raise
        return []
    return cases[:count]


def _as_sent(case: Case, *, conditional: bool) -> WireRequest:
    prepared = Request(
        **case.as_transport_kwargs(base_url="http://testserver")
    ).prepare()
    dropped = _CLIENT_HEADERS if conditional else (*_CLIENT_HEADERS, *_PRECONDITIONS)
    body = prepared.body or b""
    if not isinstance(body, str | bytes):
        raise TypeError(f"{case.operation.label} streams its body")
    return WireRequest(
        operation=case.operation.label,
        method=str(prepared.method),
        url=str(prepared.url).removeprefix("http://testserver"),
        headers={
            name: value if isinstance(value, str) else value.decode("latin-1")
            for name, value in prepared.headers.items()
            if name.lower() not in dropped
        },
        body=(body.encode() if isinstance(body, str) else body).decode("latin-1"),
    )
