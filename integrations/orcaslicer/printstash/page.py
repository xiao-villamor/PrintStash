"""The tab: one HTML file with its texts in the language Orca is using."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

_HERE = Path(__file__).parent
_FALLBACK = "en"


@cache
def _messages() -> dict[str, dict[str, str]]:
    return json.loads((_HERE / "messages.json").read_text(encoding="utf-8"))


def language(orca_language: str) -> str:
    """Orca says ``es``, ``zh_CN`` or ``zh_TW``; only some have texts here."""
    spoken = orca_language.replace("-", "_")
    known = _messages()
    if spoken in known:
        return spoken
    return next((k for k in known if k == spoken.split("_")[0]), _FALLBACK)


def notice(orca_language: str, message: str, name: str = "") -> str:
    return _messages()[language(orca_language)][message].replace("{name}", name)


def render(orca_language: str = _FALLBACK) -> str:
    messages = json.dumps(
        _messages()[language(orca_language)], ensure_ascii=False
    ).replace("<", "\\u003c")
    html = (_HERE / "page.html").read_text(encoding="utf-8")
    return html.replace("__MESSAGES__", messages).replace(
        "__LANGUAGE__", language(orca_language).replace("_", "-")
    )
