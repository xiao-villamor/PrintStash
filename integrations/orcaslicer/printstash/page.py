"""The tab and the panel: HTML files with their texts in the language Orca is using."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

_HERE = Path(__file__).parent
_FALLBACK = "en"


@cache
def _messages() -> dict[str, dict[str, str]]:
    return json.loads(_read("messages.json"))


def language(orca_language: str) -> str:
    """Orca says ``es``, ``zh_CN`` or ``zh_TW``; only some have texts here."""
    spoken = orca_language.replace("-", "_")
    known = _messages()
    if spoken in known:
        return spoken
    return next((k for k in known if k == spoken.split("_")[0]), _FALLBACK)


def notice(orca_language: str, message: str, name: str = "") -> str:
    return _messages()[language(orca_language)][message].replace("{name}", name)


def _read(name: str) -> str:
    return (_HERE / name).read_text(encoding="utf-8")


def render(page: str, orca_language: str = _FALLBACK) -> str:
    spoken = language(orca_language)
    messages = json.dumps(_messages()[spoken], ensure_ascii=False)
    slots = {
        "__STYLE__": _read("shared.css"),
        "__SCRIPT__": _read("shared.js"),
        "__MESSAGES__": messages.replace("<", "\\u003c"),
        "__LANGUAGE__": spoken.replace("_", "-"),
    }
    html = _read(page)
    for slot, content in slots.items():
        html = html.replace(slot, content)
    return html
