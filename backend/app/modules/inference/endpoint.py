"""Closed immutable remote endpoint configuration; URLs never come from queries."""

from __future__ import annotations

import hashlib
import json
import secrets

from pydantic import Field

from app.schemas import endpoint_parameters


class EndpointConfig(endpoint_parameters.EndpointParameters):
    configuration_version: str = Field(
        default_factory=lambda: secrets.token_hex(16), pattern=r"^[0-9a-f]{32}$"
    )

    @property
    def identity(self) -> str:
        # Server-owned immutable version includes credential changes without
        # exposing credential hashes or depending on the installation JWT key.
        public = self.model_dump(exclude={"api_key", "headers"}, exclude_none=True)
        return hashlib.sha256(
            json.dumps(public, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
