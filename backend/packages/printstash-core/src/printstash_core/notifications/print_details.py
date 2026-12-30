"""What a notification says about a print: its name, its end and the reason."""

from __future__ import annotations

from typing import Any

UNSEEN_END = "Print outcome unknown"
_UNSEEN_LINE = (
    "What happened: PrintStash did not see how the print ended. Look at the printer."
)


def ended_unseen(context: dict[str, Any]) -> bool:
    """Whether the print is stored as failed only because nobody saw it end."""
    return context.get("outcome_unknown") is True


def happened_lines(context: dict[str, Any]) -> list[str]:
    return [_UNSEEN_LINE] if ended_unseen(context) else []


def file_name(context: dict[str, Any]) -> Any:
    """The name the app shows. A message queued by an older version has only the raw one."""
    return context.get("display_name") or context.get("filename")


def fault_words(context: dict[str, Any]) -> str:
    """The cause, the part and the code a printer gave, as far as they are known."""
    part, code = context.get("fault_part"), context.get("fault_code")
    words = (
        context.get("cause"),
        f"reported by {part}" if part else None,
        f"printer error {code}" if code else None,
    )
    return ", ".join(word for word in words if word)


def reason_lines(context: dict[str, Any]) -> list[str]:
    """Why a print failed. The code of a maker replaces the bare number it came as."""
    if ended_unseen(context):
        return []
    if context.get("event") == "print_failed" and context.get("fault_code"):
        return [f"Reason: {fault_words(context)}"]
    return [f"Error: {context['error']}"] if context.get("error") else []
