"""Defends the one sentence the MCP consent page has in two places.

The server writes the page in English and the frontend catalogs translate it. A
drifted key leaves a permission in English for everyone else, and drifted text
makes the page describe an access differently once its script runs.
"""

import json
from pathlib import Path

from app.api.mcp_oauth_pages import COPY

CATALOG = Path(__file__).parents[3] / "frontend/src/locales/en.json"


class TestCopy:
    def test_matches_the_english_catalog(self):
        messages = json.loads(CATALOG.read_text())

        assert COPY == {
            key: text for key, text in messages.items() if key.startswith("oauth.")
        }
