"""Publish the application's validation envelope for FastAPI's generated 422s."""

from fastapi import FastAPI

_VALIDATION = "#/components/schemas/HTTPValidationError"
_REDACTED = "RedactedValidationError"
_EXACT_REFUSALS = {
    ("post", "/api/v1/models/{model_id}/print-jobs"): {
        "detail": {"code": "printer_required"}
    },
    ("put", "/api/v1/printers/{printer_id}/config/file"): {
        "detail": "request_validation_failed"
    },
}


def redacts_validation(path: str) -> bool:
    match path.strip("/").split("/"):
        case ["api", "v1", "snapshots", *_]:
            return True
        case ["api", "v1", "printers"] | ["api", "v1", "printers", _]:
            return True
        case ["api", "v1", "printers", _, "cameras", *_]:
            return True
        case _:
            return path.startswith(("/api/v1/config/ai-search", "/api/v1/energy/"))


def _refusal(issue: dict) -> dict:
    validation = "request_validation_failed"
    return {
        "oneOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["detail", "errors"],
                "properties": {
                    "detail": {"const": validation, "type": "string"},
                    "errors": {"type": "array", "minItems": 1, "items": issue},
                },
            },
            {
                "type": "object",
                "required": ["detail"],
                "not": {"required": ["errors"]},
                "properties": {
                    "detail": {
                        "type": "string",
                        "pattern": r"\S",
                        "not": {"const": validation},
                    },
                },
            },
        ]
    }


class PrintStashAPI(FastAPI):
    def openapi(self) -> dict:
        if self.openapi_schema is not None:
            return self.openapi_schema
        document = super().openapi()
        schemas = document.get("components", {}).get("schemas", {})
        if "HTTPValidationError" not in schemas:
            return document
        schemas["HTTPValidationError"] = _refusal(
            {"$ref": "#/components/schemas/ValidationError"}
        )
        issue = schemas["ValidationError"]["properties"]
        schemas[_REDACTED] = _refusal(
            {
                "type": "object",
                "required": ["loc", "type"],
                "additionalProperties": False,
                "properties": {name: issue[name] for name in ("loc", "type")},
            }
        )
        for path, operations in document["paths"].items():
            for method, operation in operations.items():
                response = operation.get("responses", {}).get("422", {})
                content = response.get("content", {}).get("application/json", {})
                if content.get("schema") != {"$ref": _VALIDATION}:
                    continue
                if redacts_validation(path):
                    content["schema"] = {"$ref": f"#/components/schemas/{_REDACTED}"}
                elif exact := _EXACT_REFUSALS.get((method, path)):
                    content["schema"] = {
                        "oneOf": [{"$ref": _VALIDATION}, {"const": exact}]
                    }
        return document
