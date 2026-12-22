"""One request per integer an API operation accepts, derived from its OpenAPI.

``integer_requests(app.openapi(), value)`` walks every operation and yields a
request for each integer in its path, query or body, with *value* in that place
and the smallest valid content everywhere else. The list comes from the schema
the application publishes, so an operation added tomorrow is included without
anyone naming it here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

_METHODS = ("get", "post", "put", "patch", "delete")

_FORMATS = {
    "date-time": "2026-01-01T00:00:00Z",
    "date": "2026-01-01",
    "uuid": "00000000-0000-4000-8000-000000000000",
    "uri": "http://printer.invalid",
    "email": "maker@example.com",
}
_TEXTS = (
    "x",
    "1",
    "a" * 32,
    "a" * 43,
    "a" * 64,
    f"sha256:{'a' * 64}",
    f"spoolman-target-e{'a' * 32}-v1",
    "2026-01-01",
    "EUR",
)

_UNPUBLISHED_FIELD_RULES: dict[str, dict[str, Any]] = {
    "/api/v1/fleet/queue": {"strategy": "least_busy"},
    "/api/v1/spoolman/reservations/preview": {
        "strategy": "least_busy",
        "mode": "batch",
    },
    "/api/v1/inbox/batch": {"action": "set_collection"},
    "/api/v1/printers": {"moonraker_url": "http://printer.invalid"},
    "/api/v1/energy/connections/{connection_id}": {"name": "x"},
    "/api/v1/subjects/{subject_type}/{subject_id}/caption": {"text": "x"},
}


@dataclass(frozen=True)
class IntegerRequest:
    """A request that carries the value under test in exactly one place."""

    method: str
    path: str
    place: tuple[str, ...]
    url: str
    params: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    content: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.method.upper()} {self.path} {'.'.join(self.place)}"


def integer_requests(document: dict[str, Any], value: int) -> Iterator[IntegerRequest]:
    schemas = _Schemas(document, value)
    for path, item in document["paths"].items():
        for method in _METHODS:
            if method in item:
                yield from _operation_requests(schemas, method, path, item[method])


def _operation_requests(
    schemas: _Schemas, method: str, path: str, operation: dict[str, Any]
) -> Iterator[IntegerRequest]:
    parameters = [schemas.resolve(p) for p in operation.get("parameters", [])]
    smallest: dict[str, dict[str, Any]] = {
        place: {
            p["name"]: schemas.smallest(p["schema"])
            for p in parameters
            if p["in"] == place and p.get("required")
        }
        for place in ("path", "query", "header")
    }
    media = operation.get("requestBody", {}).get("content", {})
    media_type = next(iter(media), None)
    body_schema = media[media_type].get("schema", {}) if media_type else {}
    body = schemas.smallest(body_schema)

    def request(place, *, sent_path=None, sent_query=None, sent_body=body):
        return IntegerRequest(
            method=method,
            path=path,
            place=place,
            url=path.format(**{**smallest["path"], **(sent_path or {})}),
            params={**smallest["query"], **(sent_query or {})},
            headers={name: str(text) for name, text in smallest["header"].items()},
            content=_content(schemas, path, media_type, body_schema, sent_body),
        )

    for parameter in parameters:
        name = parameter["name"]
        for place, sent in schemas.with_integer(parameter["schema"]):
            if parameter["in"] == "path":
                yield request(("path", name), sent_path={name: sent})
            elif parameter["in"] == "query":
                yield request(("query", name, *place), sent_query={name: sent})
            else:
                raise NotImplementedError(f"integer {parameter['in']} in {path}")
    for place, sent in schemas.with_integer(body_schema):
        yield request(("body", *place), sent_body=sent)


def _content(
    schemas: _Schemas, path: str, media_type: str | None, schema: Any, body: Any
) -> dict[str, Any]:
    if media_type is None:
        return {}
    if media_type == "application/json":
        related = _UNPUBLISHED_FIELD_RULES.get(path, {})
        return {"json": {**related, **body} if isinstance(body, dict) else body}
    if media_type == "multipart/form-data":
        files = schemas.file_fields(schema)
        return {
            "data": {k: v for k, v in body.items() if k not in files},
            "files": [(k, ("part.stl", b"x")) for k in body if k in files],
        }
    return {"content": b"x"}


class _Schemas:
    def __init__(self, document: dict[str, Any], value: int) -> None:
        self._document = document
        self._value = value

    def resolve(self, schema: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in schema:
            target: Any = self._document
            for key in schema["$ref"].removeprefix("#/").split("/"):
                target = target[key]
            schema = target
        return schema

    def file_fields(self, schema: dict[str, Any]) -> set[str]:
        return {
            name
            for name, declared in self.resolve(schema)["properties"].items()
            if any(
                option.get("format") == "binary" or "contentMediaType" in option
                for option in (declared, *self._options(self.resolve(declared)))
            )
        }

    def smallest(self, schema: dict[str, Any]) -> Any:
        """The smallest content the schema accepts."""
        schema = self.resolve(schema)
        for fixed in ("default", "const"):
            if fixed in schema:
                return schema[fixed]
        if "enum" in schema:
            return schema["enum"][0]
        if options := self._options(schema):
            return self.smallest(options[0])
        match schema.get("type"):
            case "string":
                return self._text(schema)
            case "integer":
                return int(self._number(schema))
            case "number":
                return self._number(schema)
            case "boolean":
                return True
            case "array":
                return [self.smallest(schema["items"])] * schema.get("minItems", 0)
            case "null":
                return None
        properties = schema.get("properties", {})
        return {
            name: self.smallest(properties[name]) for name in schema.get("required", [])
        }

    def with_integer(
        self, schema: dict[str, Any], seen: tuple[str, ...] = ()
    ) -> Iterator[tuple[tuple[str, ...], Any]]:
        """Each place an integer goes, with content that has the value there."""
        if reference := schema.get("$ref"):
            if reference in seen:
                return
            seen = (*seen, reference)
            schema = self.resolve(schema)
        if options := self._options(schema):
            for option in options:
                yield from self.with_integer(option, seen)
        elif schema.get("type") == "integer":
            if "const" not in schema and "enum" not in schema:
                yield (), self._value
        elif schema.get("type") == "array":
            items = schema.get("items", {})
            padding = max(schema.get("minItems", 1) - 1, 0)
            for place, sent in self.with_integer(items, seen):
                yield ("[]", *place), [sent, *[self.smallest(items)] * padding]
        elif "properties" in schema:
            for name, declared in schema["properties"].items():
                for place, sent in self.with_integer(declared, seen):
                    yield (name, *place), {**self.smallest(schema), name: sent}
        elif isinstance(values := schema.get("additionalProperties"), dict):
            for place, sent in self.with_integer(values, seen):
                yield ("*", *place), {"1": sent}

    @staticmethod
    def _options(schema: dict[str, Any]) -> list[dict[str, Any]]:
        return next((schema[k] for k in ("anyOf", "oneOf", "allOf") if k in schema), [])

    @staticmethod
    def _number(schema: dict[str, Any]) -> float:
        lowest = max(schema.get("minimum", 1), schema.get("exclusiveMinimum", 0) + 1)
        return min(lowest, schema.get("maximum", lowest))

    @staticmethod
    def _text(schema: dict[str, Any]) -> str:
        """A text the schema accepts, or one it refuses if no sample matches.

        An unusual pattern makes that request answer 422 for its text. It is
        still sent, so a new pattern never breaks the sweep.
        """
        if schema.get("format") in _FORMATS:
            return _FORMATS[schema["format"]]
        shortest, longest = schema.get("minLength", 0), schema.get("maxLength")
        for text in (*_TEXTS, "x" * shortest):
            if (
                len(text) >= shortest
                and (longest is None or len(text) <= longest)
                and re.search(schema.get("pattern", ""), text)
            ):
                return text
        return "x"
